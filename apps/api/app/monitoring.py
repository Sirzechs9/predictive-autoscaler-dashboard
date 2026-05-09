from __future__ import annotations

import math
import os
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException, status
from pydantic import BaseModel

from .dashboard import (
    DEFAULT_DECISION_PROMQL,
    DEFAULT_PROMETHEUS_URL,
    DEFAULT_PROMQL,
    parse_window,
)
from .db import list_scale_events


class MonitoringPoint(BaseModel):
    timestamp: str
    value: float | None


class MonitoringSeries(BaseModel):
    name: str
    query: str
    points: list[MonitoringPoint]


class MonitoringPanel(BaseModel):
    key: str
    title: str
    unit: str
    series: list[MonitoringSeries]


class ScaleEvent(BaseModel):
    id: int
    timestamp: str
    source: str
    mode: str
    direction: str
    target: str | None
    success: bool
    reason: str


class MonitoringOverview(BaseModel):
    window: str
    step: int
    generated_at: str
    panels: list[MonitoringPanel]
    recent_scale_events: list[ScaleEvent]


class MonitoringQueryRequest(BaseModel):
    query: str
    window: str = "120m"
    step: int = 60


class MonitoringQueryResponse(BaseModel):
    query: str
    window: str
    step: int
    generated_at: str
    series: list[MonitoringSeries]


PANEL_DEFINITIONS = [
    {
        "key": "cpu_request_capacity",
        "title": "CPU request vs capacity",
        "unit": "cores",
        "queries": [
            ("CPU request", "PROMQL_CPU_REQ", DEFAULT_PROMQL["cpu_req"]),
            ("CPU capacity", "PROMQL_CPU_CAP", DEFAULT_PROMQL["cpu_cap"]),
        ],
    },
    {
        "key": "memory_request_capacity",
        "title": "Memory request vs capacity",
        "unit": "GiB",
        "queries": [
            ("Memory request", "PROMQL_MEM_REQ", DEFAULT_PROMQL["mem_req"]),
            ("Memory capacity", "PROMQL_MEM_CAP", DEFAULT_PROMQL["mem_cap"]),
        ],
    },
    {
        "key": "pending_pods",
        "title": "Pending pods",
        "unit": "pods",
        "queries": [
            ("Pending pods", "PROMQL_PENDING_PODS", DEFAULT_PROMQL["pending_pods"]),
        ],
    },
    {
        "key": "running_pods",
        "title": "Running pods",
        "unit": "pods",
        "queries": [
            ("Running pods", "PROMQL_RUNNING_PODS", DEFAULT_DECISION_PROMQL["running_pods"]),
        ],
    },
    {
        "key": "ready_workers",
        "title": "Ready worker nodes",
        "unit": "nodes",
        "queries": [
            ("Ready workers", "PROMQL_CURRENT_WORKERS", DEFAULT_DECISION_PROMQL["current_workers"]),
        ],
    },
    {
        "key": "cpu_usage",
        "title": "CPU usage percent",
        "unit": "%",
        "queries": [
            ("CPU usage", "PROMQL_CURRENT_CPU_USAGE", DEFAULT_DECISION_PROMQL["current_cpu_usage"]),
        ],
    },
]


def build_monitoring_overview(window: str = "120m", step: int = 60) -> MonitoringOverview:
    safe_step = normalize_step(step)
    start, end = query_window(window)
    panels: list[MonitoringPanel] = []

    for definition in PANEL_DEFINITIONS:
        panel_series: list[MonitoringSeries] = []
        for label, env_name, default_query in definition["queries"]:
            query = os.getenv(env_name, default_query).strip()
            series = query_prometheus_range(query=query, start=start, end=end, step=safe_step, fallback_name=label)
            if series:
                panel_series.extend(series_with_name(series, label))
            else:
                panel_series.append(MonitoringSeries(name=label, query=query, points=[]))
        panels.append(
            MonitoringPanel(
                key=definition["key"],
                title=definition["title"],
                unit=definition["unit"],
                series=panel_series,
            )
        )

    return MonitoringOverview(
        window=window,
        step=safe_step,
        generated_at=datetime.now(timezone.utc).isoformat(),
        panels=panels,
        recent_scale_events=[ScaleEvent(**event) for event in list_scale_events(limit=50)],
    )


def run_promql_query(payload: MonitoringQueryRequest) -> MonitoringQueryResponse:
    query = validate_query(payload.query)
    safe_step = normalize_step(payload.step)
    start, end = query_window(payload.window)
    series = query_prometheus_range(query=query, start=start, end=end, step=safe_step, fallback_name="Query result")
    return MonitoringQueryResponse(
        query=query,
        window=payload.window,
        step=safe_step,
        generated_at=datetime.now(timezone.utc).isoformat(),
        series=series,
    )


def query_window(window: str) -> tuple[int, int]:
    window_seconds = parse_window(window)
    end = int(time.time())
    return end - window_seconds, end


def normalize_step(step: int) -> int:
    if step < 15 or step > 3600:
        raise HTTPException(status_code=400, detail="step must be between 15 and 3600 seconds")
    return step


def validate_query(query: str) -> str:
    value = query.strip()
    if not value:
        raise HTTPException(status_code=400, detail="query is required")
    if len(value) > 2000:
        raise HTTPException(status_code=400, detail="query is too long")
    return value


def query_prometheus_range(
    *,
    query: str,
    start: int,
    end: int,
    step: int,
    fallback_name: str,
) -> list[MonitoringSeries]:
    prometheus_url = os.getenv("PROMETHEUS_URL", DEFAULT_PROMETHEUS_URL)
    try:
        with httpx.Client(timeout=10) as client:
            response = client.get(
                f"{prometheus_url.rstrip('/')}/api/v1/query_range",
                params={"query": query, "start": start, "end": end, "step": step},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Prometheus is unavailable while querying monitoring data: {exc}",
        ) from exc

    payload = response.json() if response.content else {}
    if response.status_code != 200:
        message = payload.get("error") or payload.get("detail") or "Prometheus query failed"
        raise HTTPException(status_code=400, detail=message)
    if payload.get("status") != "success":
        raise HTTPException(status_code=400, detail=payload.get("error") or "Prometheus returned an unsuccessful response")

    return parse_prometheus_series(payload, query=query, fallback_name=fallback_name)


def parse_prometheus_series(payload: dict[str, Any], *, query: str, fallback_name: str) -> list[MonitoringSeries]:
    results = payload.get("data", {}).get("result", [])
    series: list[MonitoringSeries] = []
    for index, result in enumerate(results):
        metric = result.get("metric", {})
        name = metric_name(metric, fallback_name=fallback_name, index=index)
        points: list[MonitoringPoint] = []
        for timestamp, raw_value in result.get("values", []):
            points.append(
                MonitoringPoint(
                    timestamp=datetime.fromtimestamp(int(float(timestamp)), timezone.utc).isoformat(),
                    value=parse_float(raw_value),
                )
            )
        series.append(MonitoringSeries(name=name, query=query, points=points))
    return series


def metric_name(metric: dict[str, str], *, fallback_name: str, index: int) -> str:
    if not metric:
        return fallback_name
    labels = [metric.get("__name__"), metric.get("node"), metric.get("pod"), metric.get("namespace")]
    readable = " · ".join(value for value in labels if value)
    if readable:
        return readable
    compact = ", ".join(f"{key}={value}" for key, value in sorted(metric.items()) if key != "__name__")
    return compact or f"{fallback_name} {index + 1}"


def parse_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def series_with_name(series: list[MonitoringSeries], label: str) -> list[MonitoringSeries]:
    if len(series) == 1:
        item = series[0]
        return [MonitoringSeries(name=label, query=item.query, points=item.points)]
    return series
