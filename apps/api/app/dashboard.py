from __future__ import annotations

import math
import os
import importlib.util
import threading
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import HTTPException, status
from pydantic import BaseModel

from .db import get_active_model


warnings.filterwarnings("ignore", category=UserWarning, module="sklearn")

FEATURE_ORDER = ["cpu_req", "cpu_cap", "mem_req", "mem_cap", "pending_pods"]
MODEL_KEYS = ["pattern1", "pattern2", "pattern3", "pattern4"]
MODEL_LABELS = {
    "pattern1": "Pattern 1",
    "pattern2": "Pattern 2",
    "pattern3": "Pattern 3",
    "pattern4": "Pattern 4",
}
MODEL_ENV_PATHS = {
    "pattern1": "MODEL_PATTERN1_PATH",
    "pattern2": "MODEL_PATTERN2_PATH",
    "pattern3": "MODEL_PATTERN3_PATH",
    "pattern4": "MODEL_PATTERN4_PATH",
}
DEFAULT_MODEL_DIR = Path(__file__).resolve().parents[1] / "models"
DEFAULT_PROMETHEUS_URL = "http://10.35.29.108:30002"
WINDOW_SIZE = 30
WORKER_NODE_FILTER = 'node!~".*master.*|.*control-plane.*"'
DASHBOARD_STEP_SECONDS = 60

DEFAULT_PROMQL = {
    "cpu_req": f'sum(kube_pod_container_resource_requests{{resource="cpu",unit="core",{WORKER_NODE_FILTER}}})',
    "cpu_cap": f'sum(kube_node_status_capacity{{resource="cpu",unit="core",{WORKER_NODE_FILTER}}})',
    "mem_req": f'sum(kube_pod_container_resource_requests{{resource="memory",unit="byte",{WORKER_NODE_FILTER}}}) / 1024 / 1024 / 1024',
    "mem_cap": f'sum(kube_node_status_capacity{{resource="memory",unit="byte",{WORKER_NODE_FILTER}}}) / 1024 / 1024 / 1024',
    "pending_pods": 'sum(kube_pod_status_phase{phase="Pending",namespace="default"})',
}
DEFAULT_DECISION_PROMQL = {
    "current_workers": f'count(kube_node_status_condition{{condition="Ready",status="true",{WORKER_NODE_FILTER}}} == 1)',
    "running_pods": 'sum(kube_pod_status_phase{phase="Running",namespace="default"})',
    "current_cpu_usage": (
        f'(sum(rate(container_cpu_usage_seconds_total{{{WORKER_NODE_FILTER},container!="",image!=""}}[5m])) '
        f'/ sum(kube_node_status_capacity{{resource="cpu",unit="core",{WORKER_NODE_FILTER}}})) * 100'
    ),
}


Decision = Literal["scale_up", "scale_down", "hold"]


class TimePoint(BaseModel):
    timestamp: str
    cpu_req: float
    cpu_cap: float
    mem_req: float
    mem_cap: float
    pending_pods: float
    prediction: float | None
    pattern1_prediction: float | None = None
    pattern2_prediction: float | None = None
    pattern3_prediction: float | None = None
    pattern4_prediction: float | None = None
    decision: Decision


class ModelStatus(BaseModel):
    key: str
    name: str
    status: Literal["ready", "unavailable", "error"]
    active: bool
    latest_prediction: float | None
    fit_error: float | None
    reason: str | None = None


class GuardrailStatus(BaseModel):
    decision: Decision
    label: str
    reason: str
    raw_prediction: float | None
    usable_cpu_capacity: float


class DashboardSummary(BaseModel):
    current_cpu_req: float
    current_cpu_cap: float
    current_mem_req: float
    current_mem_cap: float
    pending_pods: float
    active_model: str
    latest_decision: Decision


class ModelInputDebug(BaseModel):
    units: dict[str, str]
    latest_features: dict[str, float]
    active_model_scaler_min: list[float] | None = None
    active_model_scaler_max: list[float] | None = None


class DashboardOverview(BaseModel):
    window: str
    generated_at: str
    feature_order: list[str]
    summary: DashboardSummary
    guardrail: GuardrailStatus
    series: list[TimePoint]
    models: list[ModelStatus]
    timeline: list[dict[str, str]]
    model_input_debug: ModelInputDebug
    autoscaler: dict[str, Any] | None = None


def build_dashboard_overview(window: str = "120m") -> DashboardOverview:
    window_seconds = parse_window(window)
    end = int(time.time())
    visible_start = end - window_seconds
    warmup_seconds = max(0, WINDOW_SIZE - 1) * DASHBOARD_STEP_SECONDS
    query_start = visible_start - warmup_seconds

    feature_series = fetch_prometheus_features(start=query_start, end=end, step=DASHBOARD_STEP_SECONDS)
    prediction_points = align_feature_series(feature_series)
    if not prediction_points:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Prometheus returned no dashboard data for the selected window",
        )
    aligned = [
        point
        for point in prediction_points
        if iso_timestamp_to_epoch(point["timestamp"]) >= visible_start
    ]
    if not aligned:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Prometheus returned no visible dashboard data for the selected window",
        )

    registry = ModelRegistry()
    active_model = registry.active_model_key
    predictions_by_model = {
        key: registry.trim_predictions_to_visible(
            predictions=registry.predict_series(key, prediction_points),
            points=prediction_points,
            visible_start=visible_start,
        )
        for key in MODEL_KEYS
    }
    active_predictions = predictions_by_model.get(active_model, [])
    model_statuses = registry.compare_models(aligned, predictions_by_model)

    points: list[TimePoint] = []
    for index, features in enumerate(aligned):
        prediction = active_predictions[index] if index < len(active_predictions) else None
        points.append(
            TimePoint(
                timestamp=features["timestamp"],
                cpu_req=features["cpu_req"],
                cpu_cap=features["cpu_cap"],
                mem_req=features["mem_req"],
                mem_cap=features["mem_cap"],
                pending_pods=features["pending_pods"],
                prediction=prediction,
                pattern1_prediction=prediction_at(predictions_by_model["pattern1"], index),
                pattern2_prediction=prediction_at(predictions_by_model["pattern2"], index),
                pattern3_prediction=prediction_at(predictions_by_model["pattern3"], index),
                pattern4_prediction=prediction_at(predictions_by_model["pattern4"], index),
                decision="hold",
            )
        )

    latest_features = aligned[-1]
    latest_prediction = active_predictions[-1] if active_predictions else None
    autoscaler = get_autoscaler_snapshot()
    latest_guardrail = GuardrailStatus(
        decision=autoscaler.get("latest_decision", "hold"),
        label={
            "scale_up": "Scale up",
            "scale_down": "Scale down",
            "hold": "Hold",
        }.get(autoscaler.get("latest_decision", "hold"), "Hold"),
        reason=autoscaler.get("latest_reason", "Autoscaler status is unavailable."),
        raw_prediction=autoscaler.get("latest_prediction", latest_prediction),
        usable_cpu_capacity=float(latest_features["cpu_cap"]) * 0.80,
    )

    return DashboardOverview(
        window=window,
        generated_at=datetime.now(timezone.utc).isoformat(),
        feature_order=FEATURE_ORDER,
        summary=DashboardSummary(
            current_cpu_req=latest_features["cpu_req"],
            current_cpu_cap=latest_features["cpu_cap"],
            current_mem_req=latest_features["mem_req"],
            current_mem_cap=latest_features["mem_cap"],
            pending_pods=latest_features["pending_pods"],
            active_model=active_model,
            latest_decision=latest_guardrail.decision,
        ),
        guardrail=latest_guardrail,
        series=points,
        models=model_statuses,
        timeline=build_timeline(points),
        model_input_debug=registry.input_debug(active_model, latest_features),
        autoscaler=autoscaler,
    )


def prediction_at(predictions: list[float | None], index: int) -> float | None:
    return predictions[index] if index < len(predictions) else None


def get_autoscaler_snapshot() -> dict[str, Any]:
    try:
        from .autoscaler import autoscaler_service

        return autoscaler_service.status().model_dump()
    except Exception:
        return {
            "state": "unavailable",
            "autoscale_enabled": False,
            "actuator_enabled": False,
            "actuator_available": False,
            "latest_decision": "hold",
            "latest_prediction": None,
            "latest_reason": "Autoscaler service is unavailable.",
        }


def parse_window(window: str) -> int:
    if window.endswith("m") and window[:-1].isdigit():
        minutes = int(window[:-1])
        if 5 <= minutes <= 24 * 60:
            return minutes * 60
    if window.endswith("h") and window[:-1].isdigit():
        hours = int(window[:-1])
        if 1 <= hours <= 24:
            return hours * 3600
    raise HTTPException(status_code=400, detail="window must be between 5m and 24h")


def fetch_prometheus_features(start: int, end: int, step: int) -> dict[str, list[tuple[int, float]]]:
    prometheus_url = os.getenv("PROMETHEUS_URL", DEFAULT_PROMETHEUS_URL)

    results: dict[str, list[tuple[int, float]]] = {}
    with httpx.Client(timeout=10) as client:
        for feature in FEATURE_ORDER:
            query = os.getenv(f"PROMQL_{feature.upper()}", DEFAULT_PROMQL[feature]).strip()
            try:
                response = client.get(
                    f"{prometheus_url.rstrip('/')}/api/v1/query_range",
                    params={"query": query, "start": start, "end": end, "step": step},
                )
            except httpx.HTTPError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Prometheus is unavailable while querying {feature}: {exc}",
                ) from exc
            if response.status_code != 200:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Prometheus query failed for {feature}",
                )
            payload = response.json()
            if payload.get("status") != "success":
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Prometheus returned an unsuccessful response for {feature}",
                )
            results[feature] = parse_prometheus_matrix(payload)
    return results


def fetch_prometheus_decision_metrics() -> dict[str, float]:
    prometheus_url = os.getenv("PROMETHEUS_URL", DEFAULT_PROMETHEUS_URL)
    metrics: dict[str, float] = {}
    with httpx.Client(timeout=10) as client:
        for metric, default_query in DEFAULT_DECISION_PROMQL.items():
            query = os.getenv(f"PROMQL_{metric.upper()}", default_query).strip()
            try:
                response = client.get(
                    f"{prometheus_url.rstrip('/')}/api/v1/query",
                    params={"query": query},
                )
            except httpx.HTTPError:
                metrics[metric] = 0.0
                continue
            if response.status_code != 200:
                metrics[metric] = 0.0
                continue
            payload = response.json()
            metrics[metric] = parse_prometheus_vector_value(payload)
    return metrics


def parse_prometheus_vector_value(payload: dict[str, Any]) -> float:
    try:
        result = payload.get("data", {}).get("result", [])
        if not result:
            return 0.0
        value = float(result[0].get("value", [0, 0])[1])
        return value if math.isfinite(value) else 0.0
    except (TypeError, ValueError, IndexError):
        return 0.0


def parse_prometheus_matrix(payload: dict[str, Any]) -> list[tuple[int, float]]:
    result = payload.get("data", {}).get("result", [])
    if not result:
        return []

    values = result[0].get("values", [])
    parsed: list[tuple[int, float]] = []
    for timestamp, raw_value in values:
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            value = 0.0
        parsed.append((int(float(timestamp)), value if math.isfinite(value) else 0.0))
    return parsed


def align_feature_series(series: dict[str, list[tuple[int, float]]]) -> list[dict[str, float | str]]:
    timestamps = sorted({timestamp for values in series.values() for timestamp, _ in values})
    value_maps = {
        feature: {timestamp: value for timestamp, value in values}
        for feature, values in series.items()
    }

    aligned: list[dict[str, float | str]] = []
    for timestamp in timestamps:
        point = {
            "timestamp": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
        }
        for feature in FEATURE_ORDER:
            point[feature] = value_maps.get(feature, {}).get(timestamp, 0.0)
        aligned.append(point)
    return aligned


def iso_timestamp_to_epoch(value: float | str) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())


class ModelRegistry:
    def __init__(self) -> None:
        self.active_model_key = get_active_model()
        if self.active_model_key not in MODEL_KEYS:
            self.active_model_key = "pattern2"
        self.lookback_steps = int(os.getenv("MODEL_LOOKBACK_STEPS", str(WINDOW_SIZE)))
        self._models: dict[str, ModelBundle] = {}
        self._load_errors: dict[str, str] = {}

    def compare_models(
        self,
        points: list[dict[str, float | str]],
        predictions_by_model: dict[str, list[float | None]] | None = None,
    ) -> list[ModelStatus]:
        statuses: list[ModelStatus] = []
        for key in MODEL_KEYS:
            predictions = (
                predictions_by_model[key]
                if predictions_by_model and key in predictions_by_model
                else self.predict_series(key, points)
            )
            latest_prediction = predictions[-1] if predictions else None
            statuses.append(
                ModelStatus(
                    key=key,
                    name=MODEL_LABELS[key],
                    status="ready" if latest_prediction is not None else self._status_for(key),
                    active=key == self.active_model_key,
                    latest_prediction=latest_prediction,
                    fit_error=calculate_recent_fit(points, predictions),
                    reason=self._load_errors.get(key),
                )
            )
        return statuses

    def predict_series(self, key: str, points: list[dict[str, float | str]]) -> list[float | None]:
        bundle = self._load_model(key)
        predictions: list[float | None] = []
        for index in range(len(points)):
            window = points[max(0, index - self.lookback_steps + 1) : index + 1]
            if not bundle or len(window) < self.lookback_steps:
                predictions.append(None)
                continue
            predictions.append(self._predict_point(bundle, window))
        return predictions

    def trim_predictions_to_visible(
        self,
        predictions: list[float | None],
        points: list[dict[str, float | str]],
        visible_start: int,
    ) -> list[float | None]:
        return [
            prediction
            for prediction, point in zip(predictions, points)
            if iso_timestamp_to_epoch(point["timestamp"]) >= visible_start
        ]

    def _status_for(self, key: str) -> Literal["unavailable", "error"]:
        error = self._load_errors.get(key)
        return "error" if error and not error.startswith("Model file not found") else "unavailable"

    def model_ready(self, key: str) -> bool:
        return self._load_model(key) is not None

    def model_error(self, key: str) -> str | None:
        self._load_model(key)
        return self._load_errors.get(key)

    def _load_model(self, key: str) -> "ModelBundle | None":
        if key in self._models:
            return self._models[key]
        if key in self._load_errors:
            return None

        model_path = self._model_path(key)
        if not model_path.exists():
            self._load_errors[key] = f"Model file not found: {model_path}"
            return None

        input_scaler_path = self._input_scaler_path(key)
        target_scaler_path = self._target_scaler_path(key)
        if not input_scaler_path.exists():
            self._load_errors[key] = f"Input scaler file not found: {input_scaler_path}"
            return None
        if not target_scaler_path.exists():
            self._load_errors[key] = f"Target scaler file not found: {target_scaler_path}"
            return None

        cache_key = self._model_cache_key(model_path, input_scaler_path, target_scaler_path)
        with _MODEL_CACHE_LOCK:
            cached = _MODEL_CACHE.get(cache_key)
        if cached:
            self._models[key] = cached
            return cached

        try:
            try:
                import keras  # type: ignore
            except Exception:
                from tensorflow import keras  # type: ignore
            import joblib  # type: ignore

            bundle = ModelBundle(
                model=keras.models.load_model(model_path, compile=False),
                input_scaler=joblib.load(input_scaler_path),
                target_scaler=joblib.load(target_scaler_path),
            )
            with _MODEL_CACHE_LOCK:
                _MODEL_CACHE[cache_key] = bundle
            self._models[key] = bundle
            return bundle
        except Exception as exc:  # pragma: no cover - depends on installed ML runtime/model files
            self._load_errors[key] = str(exc)
            return None

    def _model_cache_key(self, model_path: Path, input_scaler_path: Path, target_scaler_path: Path) -> str:
        return "|".join(
            str(path.resolve())
            for path in (model_path, input_scaler_path, target_scaler_path)
        )

    def _model_path(self, key: str) -> Path:
        configured = os.getenv(MODEL_ENV_PATHS[key])
        if configured:
            return Path(configured)
        pattern_number = key.replace("pattern", "")
        return DEFAULT_MODEL_DIR / key / f"Pattern{pattern_number}_LSTM_Model.keras"

    def _input_scaler_path(self, key: str) -> Path:
        configured = os.getenv(f"MODEL_{key.upper()}_INPUT_SCALER_PATH")
        if configured:
            return Path(configured)
        pattern_number = key.replace("pattern", "")
        pattern_dir = DEFAULT_MODEL_DIR / key
        for filename in (
            f"Pattern{pattern_number}_Scaler_Inputs.pkl",
            f"Pattern{pattern_number}_Scaler_input.pkl",
        ):
            candidate = pattern_dir / filename
            if candidate.exists():
                return candidate
        return pattern_dir / f"Pattern{pattern_number}_Scaler_Inputs.pkl"

    def _target_scaler_path(self, key: str) -> Path:
        configured = os.getenv(f"MODEL_{key.upper()}_TARGET_SCALER_PATH")
        if configured:
            return Path(configured)
        pattern_number = key.replace("pattern", "")
        return DEFAULT_MODEL_DIR / key / f"Pattern{pattern_number}_Scaler_Target.pkl"

    def _predict_point(self, bundle: "ModelBundle", window: list[dict[str, float | str]]) -> float | None:
        try:
            import numpy as np  # type: ignore

            raw_input = np.array(
                [[float(point[feature]) for feature in FEATURE_ORDER] for point in window],
                dtype="float32",
            )
            scaled_input = bundle.input_scaler.transform(raw_input)
            model_input = scaled_input.reshape(1, len(window), len(FEATURE_ORDER))
            prediction = bundle.model.predict(model_input, verbose=0)
            predicted_cores = bundle.target_scaler.inverse_transform(prediction)[0][0]
            return max(0.0, float(np.ravel(predicted_cores)[0]))
        except Exception:
            return None

    def input_debug(self, key: str, latest_features: dict[str, float | str]) -> ModelInputDebug:
        bundle = self._load_model(key)
        scaler_min = scaler_values(bundle.input_scaler, "data_min_") if bundle else None
        scaler_max = scaler_values(bundle.input_scaler, "data_max_") if bundle else None
        return ModelInputDebug(
            units={
                "cpu_req": "cores",
                "cpu_cap": "cores",
                "mem_req": "GiB",
                "mem_cap": "GiB",
                "pending_pods": "count",
            },
            latest_features={
                feature: float(latest_features[feature])
                for feature in FEATURE_ORDER
            },
            active_model_scaler_min=scaler_min,
            active_model_scaler_max=scaler_max,
        )


class ModelBundle(BaseModel):
    model: Any
    input_scaler: Any
    target_scaler: Any

    class Config:
        arbitrary_types_allowed = True


_MODEL_CACHE: dict[str, ModelBundle] = {}
_MODEL_CACHE_LOCK = threading.Lock()


def scaler_values(scaler: Any, attribute: str) -> list[float] | None:
    values = getattr(scaler, attribute, None)
    if values is None:
        return None
    try:
        return [float(value) for value in values]
    except TypeError:
        return None


def calculate_recent_fit(points: list[dict[str, float | str]], predictions: list[float | None]) -> float | None:
    errors: list[float] = []
    for index, prediction in enumerate(predictions[:-5]):
        if prediction is None or index + 5 >= len(points):
            continue
        actual = float(points[index + 5]["cpu_req"])
        errors.append(abs(actual - prediction))
    if not errors:
        return None
    return round(sum(errors[-12:]) / min(len(errors), 12), 3)


def evaluate_visual_decision(
    point: dict[str, float | str],
    prediction: float | None,
    recent_points: list[dict[str, float | str]],
) -> GuardrailStatus:
    cpu_cap = float(point["cpu_cap"])
    pending_pods = float(point["pending_pods"])
    usable_capacity = cpu_cap * float(os.getenv("GUARDRAIL_USABLE_CPU_RATIO", "0.82"))
    scale_down_ratio = float(os.getenv("GUARDRAIL_SCALE_DOWN_CPU_RATIO", "0.45"))
    predicted = prediction if prediction is not None else float(point["cpu_req"])

    if pending_pods > 0:
        return GuardrailStatus(
            decision="scale_up",
            label="Scale up",
            reason="Pending pods are present, so readiness is at risk.",
            raw_prediction=prediction,
            usable_cpu_capacity=usable_capacity,
        )
    if usable_capacity > 0 and predicted >= usable_capacity:
        return GuardrailStatus(
            decision="scale_up",
            label="Scale up",
            reason="Predicted CPU request is close to usable CPU capacity.",
            raw_prediction=prediction,
            usable_cpu_capacity=usable_capacity,
        )
    if has_sustained_low_utilization(recent_points, cpu_cap, scale_down_ratio):
        return GuardrailStatus(
            decision="scale_down",
            label="Scale down",
            reason="Recent and predicted CPU requests are comfortably below capacity.",
            raw_prediction=prediction,
            usable_cpu_capacity=usable_capacity,
        )
    return GuardrailStatus(
        decision="hold",
        label="Hold",
        reason="Predicted demand remains inside guardrail limits.",
        raw_prediction=prediction,
        usable_cpu_capacity=usable_capacity,
    )


def evaluate_decision_engine(
    point: dict[str, float | str],
    prediction: float | None,
    decision_metrics: dict[str, float],
) -> GuardrailStatus:
    if prediction is None:
        return GuardrailStatus(
            decision="hold",
            label="Hold",
            reason="Active model has not produced a prediction yet.",
            raw_prediction=None,
            usable_cpu_capacity=float(point["cpu_cap"]),
        )

    try:
        engine = load_decision_engine()
        action, reason = engine.decide(
            predicted_cores=prediction,
            current_workers=int(decision_metrics.get("current_workers", 0)),
            pending_pods=int(float(point["pending_pods"])),
            current_cpu_usage=float(decision_metrics.get("current_cpu_usage", 0.0)),
            current_cpu_req=float(point["cpu_req"]),
        )
    except Exception as exc:
        fallback = evaluate_visual_decision(point, prediction, [point])
        return GuardrailStatus(
            decision=fallback.decision,
            label=fallback.label,
            reason=f"DecisionEngine unavailable; visual guardrail fallback used. {exc}",
            raw_prediction=prediction,
            usable_cpu_capacity=fallback.usable_cpu_capacity,
        )

    decision = map_engine_action(action)
    return GuardrailStatus(
        decision=decision,
        label={
            "scale_up": "Scale up",
            "scale_down": "Scale down",
            "hold": "Hold",
        }[decision],
        reason=reason,
        raw_prediction=prediction,
        usable_cpu_capacity=float(point["cpu_cap"]) * 0.80,
    )


def load_decision_engine() -> Any:
    engine_path = DEFAULT_MODEL_DIR / "DecisionEngine" / "DecisionEngineV2.py"
    spec = importlib.util.spec_from_file_location("decision_engine_v2", engine_path)
    if not spec or not spec.loader:
        raise RuntimeError(f"Cannot load DecisionEngine from {engine_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DecisionEngine(
        cores_per_node=float(os.getenv("DECISION_CORES_PER_NODE", "4.0")),
        max_workers=int(os.getenv("DECISION_MAX_WORKERS", "2")),
        min_workers=int(os.getenv("DECISION_MIN_WORKERS", "1")),
    )


def map_engine_action(action: str) -> Decision:
    if action == "SCALE_OUT":
        return "scale_up"
    if action == "SCALE_IN":
        return "scale_down"
    return "hold"


def has_sustained_low_utilization(
    recent_points: list[dict[str, float | str]],
    cpu_cap: float,
    scale_down_ratio: float,
) -> bool:
    if cpu_cap <= 0 or len(recent_points) < 6:
        return False
    tail = recent_points[-6:]
    return all(float(point["cpu_req"]) < cpu_cap * scale_down_ratio and float(point["pending_pods"]) == 0 for point in tail)


def build_timeline(points: list[TimePoint]) -> list[dict[str, str]]:
    if not points:
        return []
    return [
        {
            "timestamp": points[-1].timestamp,
            "decision": "hold",
            "label": "Decision markers hidden; autoscaler status shows the real latest action",
        }
    ]
