from __future__ import annotations

import os
import smtplib
import threading
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any, Literal

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, EmailStr, Field

from .dashboard import DEFAULT_PROMETHEUS_URL, fetch_prometheus_decision_metrics, fetch_prometheus_features
from .db import (
    create_alert_rule,
    delete_alert_rule,
    list_alert_events,
    list_alert_rules,
    record_alert_event,
    update_alert_rule,
)


AlertCondition = Literal[
    "pending_pods_gt",
    "cpu_request_utilization_gt",
    "memory_request_utilization_gt",
    "cpu_usage_gt",
    "ai_recommendation_scale_up",
    "custom_promql_gt",
]

VALID_CONDITIONS = {
    "pending_pods_gt",
    "cpu_request_utilization_gt",
    "memory_request_utilization_gt",
    "cpu_usage_gt",
    "ai_recommendation_scale_up",
    "custom_promql_gt",
}

CONDITION_LABELS = {
    "pending_pods_gt": "Pending pods greater than",
    "cpu_request_utilization_gt": "CPU request utilization greater than",
    "memory_request_utilization_gt": "Memory request utilization greater than",
    "cpu_usage_gt": "CPU usage greater than",
    "ai_recommendation_scale_up": "AI recommends scale up",
    "custom_promql_gt": "Custom PromQL greater than",
}


class AlertRulePayload(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    condition: AlertCondition
    threshold: float | None = None
    custom_query: str | None = Field(default=None, max_length=2000)
    duration_minutes: int = Field(default=1, ge=0, le=1440)
    cooldown_minutes: int = Field(default=15, ge=1, le=1440)
    recipient_email: EmailStr
    enabled: bool = True


class AlertRuleResponse(BaseModel):
    id: int
    name: str
    condition: AlertCondition
    threshold: float | None
    custom_query: str | None
    duration_minutes: int
    cooldown_minutes: int
    recipient_email: EmailStr
    enabled: bool
    firing_since: str | None
    last_fired_at: str | None
    last_status: str
    last_message: str | None
    created_at: str
    updated_at: str


class AlertEventResponse(BaseModel):
    id: int
    rule_id: int | None
    rule_name: str
    condition: str
    status: str
    value: float | None
    threshold: float | None
    recipient_email: EmailStr
    message: str
    created_at: str


class AlertsOverview(BaseModel):
    rules: list[AlertRuleResponse]
    events: list[AlertEventResponse]
    smtp_configured: bool
    enabled_rules: int
    firing_alerts: int
    last_sent_at: str | None


class TestEmailRequest(BaseModel):
    recipient_email: EmailStr


class TestEmailResponse(BaseModel):
    success: bool
    message: str


class AlertEvaluator:
    def __init__(self) -> None:
        self.enabled = os.getenv("ALERT_EVALUATOR_ENABLED", "true").lower() == "true"
        self.interval_seconds = int(os.getenv("ALERT_EVALUATION_INTERVAL_SECONDS", "60"))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.enabled or (self._thread and self._thread.is_alive()):
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="alert-evaluator", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.evaluate_once()
            except Exception:
                pass
            self._stop_event.wait(self.interval_seconds)

    def evaluate_once(self) -> None:
        rules = [rule for rule in list_alert_rules() if rule["enabled"]]
        if not rules:
            return
        metrics = collect_alert_metrics()
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        for rule in rules:
            try:
                evaluation = evaluate_rule(rule, metrics)
            except Exception as exc:
                update_alert_rule(rule["id"], last_status="error", last_message=str(exc), firing_since=None)
                continue

            if not evaluation["firing"]:
                if rule["last_status"] == "firing":
                    message = f"{rule['name']} resolved. Current value is {format_value(evaluation['value'])}."
                    record_alert_event(
                        rule_id=rule["id"],
                        rule_name=rule["name"],
                        condition=rule["condition"],
                        status="resolved",
                        value=evaluation["value"],
                        threshold=rule["threshold"],
                        recipient_email=rule["recipient_email"],
                        message=message,
                    )
                update_alert_rule(rule["id"], last_status="inactive", last_message=evaluation["message"], firing_since=None)
                continue

            firing_since = parse_dt(rule["firing_since"]) if rule["firing_since"] else now
            if not rule["firing_since"]:
                update_alert_rule(
                    rule["id"],
                    last_status="pending",
                    last_message=evaluation["message"],
                    firing_since=now_iso,
                )
                continue

            duration_ready = (now - firing_since).total_seconds() >= rule["duration_minutes"] * 60
            if not duration_ready:
                update_alert_rule(rule["id"], last_status="pending", last_message=evaluation["message"])
                continue

            last_fired_at = parse_dt(rule["last_fired_at"]) if rule["last_fired_at"] else None
            cooldown_ready = (
                last_fired_at is None
                or (now - last_fired_at).total_seconds() >= rule["cooldown_minutes"] * 60
            )
            if not cooldown_ready:
                update_alert_rule(rule["id"], last_status="firing", last_message=evaluation["message"])
                continue

            subject = f"[Predictive Autoscaler] {rule['name']}"
            body = build_alert_email(rule, evaluation)
            success, send_message = send_email(rule["recipient_email"], subject, body)
            status = "sent" if success else "send_failed"
            message = evaluation["message"] if success else f"{evaluation['message']} Email error: {send_message}"
            record_alert_event(
                rule_id=rule["id"],
                rule_name=rule["name"],
                condition=rule["condition"],
                status=status,
                value=evaluation["value"],
                threshold=rule["threshold"],
                recipient_email=rule["recipient_email"],
                message=message,
            )
            update_alert_rule(
                rule["id"],
                last_status="firing",
                last_message=message,
                last_fired_at=now_iso,
                firing_since=rule["firing_since"],
            )


def build_alerts_overview() -> AlertsOverview:
    rules = [AlertRuleResponse(**rule) for rule in list_alert_rules()]
    events = [AlertEventResponse(**event) for event in list_alert_events(limit=100)]
    last_sent = next((event.created_at for event in events if event.status == "sent"), None)
    return AlertsOverview(
        rules=rules,
        events=events,
        smtp_configured=smtp_configured(),
        enabled_rules=sum(1 for rule in rules if rule.enabled),
        firing_alerts=sum(1 for rule in rules if rule.last_status == "firing"),
        last_sent_at=last_sent,
    )


def create_rule(payload: AlertRulePayload) -> AlertRuleResponse:
    validate_rule_payload(payload)
    return AlertRuleResponse(**create_alert_rule(**payload.model_dump()))


def update_rule(rule_id: int, payload: AlertRulePayload) -> AlertRuleResponse:
    validate_rule_payload(payload)
    updated = update_alert_rule(rule_id, **payload.model_dump(), firing_since=None, last_status="inactive")
    if not updated:
        raise HTTPException(status_code=404, detail="Alert rule not found")
    return AlertRuleResponse(**updated)


def delete_rule(rule_id: int) -> dict[str, bool]:
    if not delete_alert_rule(rule_id):
        raise HTTPException(status_code=404, detail="Alert rule not found")
    return {"deleted": True}


def get_events() -> list[AlertEventResponse]:
    return [AlertEventResponse(**event) for event in list_alert_events(limit=100)]


def send_test_email(payload: TestEmailRequest) -> TestEmailResponse:
    success, message = send_email(
        str(payload.recipient_email),
        "[Predictive Autoscaler] Test alert email",
        "This is a test email from Predictive Autoscaler alert routing.",
    )
    if not success:
        raise HTTPException(status_code=400, detail=message)
    return TestEmailResponse(success=True, message=message)


def validate_rule_payload(payload: AlertRulePayload) -> None:
    if payload.condition not in VALID_CONDITIONS:
        raise HTTPException(status_code=400, detail="Unsupported alert condition")
    if payload.condition != "ai_recommendation_scale_up" and payload.threshold is None:
        raise HTTPException(status_code=400, detail="threshold is required for this condition")
    if payload.condition == "custom_promql_gt":
        if not payload.custom_query or not payload.custom_query.strip():
            raise HTTPException(status_code=400, detail="custom_query is required for custom PromQL alerts")
    elif payload.custom_query:
        payload.custom_query = None


def collect_alert_metrics() -> dict[str, float | str]:
    end = int(time.time())
    series = fetch_prometheus_features(start=end - 60, end=end, step=60)
    latest = {key: values[-1][1] if values else 0.0 for key, values in series.items()}
    decision_metrics = fetch_prometheus_decision_metrics()
    try:
        from .autoscaler import autoscaler_service

        autoscaler = autoscaler_service.status()
        latest["ai_recommendation"] = autoscaler.latest_decision
    except Exception:
        latest["ai_recommendation"] = "hold"
    latest.update(decision_metrics)
    return latest


def evaluate_rule(rule: dict[str, Any], metrics: dict[str, float | str]) -> dict[str, Any]:
    condition = rule["condition"]
    threshold = rule["threshold"]
    value: float | None
    if condition == "pending_pods_gt":
        value = float(metrics.get("pending_pods", 0.0))
        firing = value > float(threshold)
    elif condition == "cpu_request_utilization_gt":
        cpu_req = float(metrics.get("cpu_req", 0.0))
        cpu_cap = max(float(metrics.get("cpu_cap", 0.0)), 0.001)
        value = (cpu_req / cpu_cap) * 100
        firing = value > float(threshold)
    elif condition == "memory_request_utilization_gt":
        mem_req = float(metrics.get("mem_req", 0.0))
        mem_cap = max(float(metrics.get("mem_cap", 0.0)), 0.001)
        value = (mem_req / mem_cap) * 100
        firing = value > float(threshold)
    elif condition == "cpu_usage_gt":
        value = float(metrics.get("current_cpu_usage", 0.0))
        firing = value > float(threshold)
    elif condition == "ai_recommendation_scale_up":
        value = None
        firing = metrics.get("ai_recommendation") == "scale_up"
    elif condition == "custom_promql_gt":
        query = str(rule.get("custom_query") or "").strip()
        if not query:
            raise RuntimeError("Custom PromQL query is required")
        value = query_prometheus_scalar(query)
        firing = value > float(threshold)
    else:
        raise RuntimeError(f"Unsupported condition: {condition}")
    label = CONDITION_LABELS.get(condition, condition)
    message = (
        f"{label} is firing: value {format_value(value)}"
        + (f" > threshold {format_value(threshold)}." if threshold is not None else ".")
        if firing
        else f"{label} is normal: value {format_value(value)}."
    )
    return {"firing": firing, "value": value, "message": message}


def build_alert_email(rule: dict[str, Any], evaluation: dict[str, Any]) -> str:
    return "\n".join(
        [
            "Predictive Autoscaler alert fired.",
            "",
            f"Rule: {rule['name']}",
            f"Condition: {CONDITION_LABELS.get(rule['condition'], rule['condition'])}",
            f"Query: {rule['custom_query']}" if rule.get("custom_query") else "",
            f"Current value: {format_value(evaluation['value'])}",
            f"Threshold: {format_value(rule['threshold'])}",
            f"Reason: {evaluation['message']}",
            "",
            "This alert was generated by the dashboard rule evaluator.",
        ]
    )


def query_prometheus_scalar(query: str) -> float:
    prometheus_url = os.getenv("PROMETHEUS_URL", DEFAULT_PROMETHEUS_URL)
    try:
        with httpx.Client(timeout=10) as client:
            response = client.get(
                f"{prometheus_url.rstrip('/')}/api/v1/query",
                params={"query": query},
            )
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Prometheus is unavailable for custom alert query: {exc}") from exc
    payload = response.json() if response.content else {}
    if response.status_code != 200 or payload.get("status") != "success":
        raise RuntimeError(payload.get("error") or "Prometheus custom alert query failed")
    result = payload.get("data", {}).get("result", [])
    result_type = payload.get("data", {}).get("resultType")
    try:
        if result_type == "scalar":
            return float(payload["data"]["result"][1])
        if not result:
            raise RuntimeError("Prometheus custom alert query returned no data")
        return float(result[0].get("value", [0, 0])[1])
    except (TypeError, ValueError, IndexError, KeyError) as exc:
        raise RuntimeError("Prometheus custom alert query did not return a numeric value") from exc


def smtp_configured() -> bool:
    return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM"))


def send_email(recipient: str, subject: str, body: str) -> tuple[bool, str]:
    host = os.getenv("SMTP_HOST")
    sender = os.getenv("SMTP_FROM")
    if not host or not sender:
        return False, "SMTP_HOST and SMTP_FROM are required"
    port = int(os.getenv("SMTP_PORT", "587"))
    username = os.getenv("SMTP_USERNAME")
    password = os.getenv("SMTP_PASSWORD")
    use_tls = os.getenv("SMTP_USE_TLS", "true").lower() == "true"

    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    try:
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            if use_tls:
                smtp.starttls()
            if username and password:
                smtp.login(username, password)
            smtp.send_message(message)
        return True, "Email sent"
    except Exception as exc:
        return False, str(exc)


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def format_value(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


alert_evaluator = AlertEvaluator()
