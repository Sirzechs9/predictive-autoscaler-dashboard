from __future__ import annotations

import importlib.util
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .dashboard import (
    FEATURE_ORDER,
    WINDOW_SIZE,
    ModelRegistry,
    fetch_prometheus_decision_metrics,
    fetch_prometheus_features,
    load_decision_engine,
    map_engine_action,
)
from .db import get_active_model, get_autoscaler_mode, record_scale_event


SCALE_TARGET_WORKER_IP = os.getenv("SCALE_TARGET_WORKER_IP", "10.35.29.110")
AVAILABLE_WORKERS = [SCALE_TARGET_WORKER_IP]
PROTECTED_WORKER_IPS = [
    value.strip()
    for value in os.getenv("PROTECTED_WORKER_IPS", "10.35.29.109").split(",")
    if value.strip()
]
LOOP_INTERVAL_SECONDS = int(os.getenv("AUTOSCALER_LOOP_INTERVAL_SECONDS", "60"))


class AutoscalerStatus(BaseModel):
    state: str
    mode: str
    autoscale_enabled: bool
    actuator_enabled: bool
    actuator_available: bool
    ai_actuator_state: str
    ca_runner_state: str
    ca_runner_enabled: bool
    ca_runner_pid: int | None
    ca_runner_error: str | None
    active_model: str
    history_length: int
    required_history: int
    latest_prediction: float | None
    latest_action: str
    latest_decision: str
    latest_reason: str
    latest_error: str | None
    latest_run_at: str | None
    latest_action_at: str | None
    current_workers: int
    pending_pods: int
    current_cpu_req: float
    current_cpu_usage: float
    running_pods: int
    manual_action_running: bool
    latest_manual_action: dict[str, Any] | None


class ManualScaleResult(BaseModel):
    direction: str
    mode: str
    target: str | None
    started_at: str
    finished_at: str
    success: bool
    message: str


class ManualScaleError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


class AutoscalerService:
    def __init__(self) -> None:
        self.autoscale_enabled = os.getenv("AUTOSCALER_ENABLED", "true").lower() == "true"
        self.actuator_enabled = os.getenv("AUTOSCALER_ACTUATOR_ENABLED", "true").lower() == "true"
        self.mode = os.getenv("AUTOSCALER_MODE", "ai")
        self.active_model = os.getenv("AUTOSCALER_MODEL", "pattern2")
        self.history_buffer: list[dict[str, float | str]] = []
        self._lock = threading.Lock()
        self._manual_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._engine: Any | None = None
        self._node_manager: Any | None = None
        self._status = AutoscalerStatus(
            state="stopped",
            mode=self.mode,
            autoscale_enabled=self.autoscale_enabled,
            actuator_enabled=self.actuator_enabled,
            actuator_available=False,
            ai_actuator_state="inactive",
            ca_runner_state="stopped",
            ca_runner_enabled=False,
            ca_runner_pid=None,
            ca_runner_error=None,
            active_model=self.active_model,
            history_length=0,
            required_history=WINDOW_SIZE,
            latest_prediction=None,
            latest_action="DO_NOTHING",
            latest_decision="hold",
            latest_reason="Autoscaler has not started.",
            latest_error=None,
            latest_run_at=None,
            latest_action_at=None,
            current_workers=0,
            pending_pods=0,
            current_cpu_req=0.0,
            current_cpu_usage=0.0,
            running_pods=0,
            manual_action_running=False,
            latest_manual_action=None,
        )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.mode = get_autoscaler_mode()
        self.active_model = get_active_model()
        self._engine = load_decision_engine()
        self._node_manager = self._load_node_manager()
        self._update_status(
            state="running" if self.autoscale_enabled else "disabled",
            latest_reason="Autoscaler service started.",
            actuator_available=self._node_manager is not None,
            autoscale_enabled=self.autoscale_enabled,
        )
        self._thread = threading.Thread(target=self._run_loop, name="autoscaler-service", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        self._update_status(state="stopped", latest_reason="Autoscaler service stopped.")

    def status(self) -> AutoscalerStatus:
        with self._lock:
            status = self._status.model_copy()
        try:
            from .ca_runner import ca_runner

            ca_status = ca_runner.status()
            status.ca_runner_state = ca_status.state
            status.ca_runner_enabled = ca_status.enabled
            status.ca_runner_pid = ca_status.pid
            status.ca_runner_error = ca_status.last_error
        except Exception as exc:
            status.ca_runner_state = "error"
            status.ca_runner_error = str(exc)
        return status

    def set_active_model(self, model: str) -> None:
        self.active_model = model
        self._update_status(
            active_model=model,
            latest_reason=f"Active model changed to {model}.",
        )

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._update_status(
            mode=mode,
            latest_reason=f"Autoscaler mode changed to {mode.upper()}.",
        )

    def manual_scale(self, direction: str) -> ManualScaleResult:
        if direction not in {"scale_out", "scale_in"}:
            raise ManualScaleError(400, "direction must be scale_out or scale_in")
        if not self._manual_lock.acquire(blocking=False):
            raise ManualScaleError(409, "A manual scale action is already running")

        started_at = utc_now()
        self._update_status(
            manual_action_running=True,
            latest_reason=f"Manual {direction.replace('_', ' ')} started.",
        )
        try:
            mode = get_autoscaler_mode()
            if mode == "ai":
                result = self._manual_scale_ai(direction, started_at)
            elif mode == "ca":
                result = self._manual_scale_ca(direction, started_at)
            else:
                raise ManualScaleError(400, "autoscaler mode must be ai or ca")

            self._update_status(
                manual_action_running=False,
                latest_manual_action=result.model_dump(),
                latest_action=manual_action_name(direction),
                latest_decision="scale_up" if direction == "scale_out" else "scale_down",
                latest_reason=result.message,
                latest_error=None if result.success else result.message,
                latest_action_at=result.finished_at if result.success else None,
            )
            record_scale_event(
                source="manual",
                mode=result.mode,
                direction=result.direction,
                target=result.target,
                success=result.success,
                reason=result.message,
                timestamp=result.finished_at,
            )
            return result
        except ManualScaleError as exc:
            finished_at = utc_now()
            result = ManualScaleResult(
                direction=direction,
                mode=get_autoscaler_mode(),
                target=None,
                started_at=started_at,
                finished_at=finished_at,
                success=False,
                message=exc.detail,
            )
            self._update_status(
                manual_action_running=False,
                latest_manual_action=result.model_dump(),
                latest_reason=exc.detail,
                latest_error=exc.detail,
            )
            record_scale_event(
                source="manual",
                mode=result.mode,
                direction=result.direction,
                target=result.target,
                success=False,
                reason=result.message,
                timestamp=result.finished_at,
            )
            raise
        except Exception as exc:
            finished_at = utc_now()
            message = f"Manual {direction.replace('_', ' ')} failed unexpectedly: {exc}"
            result = ManualScaleResult(
                direction=direction,
                mode=get_autoscaler_mode(),
                target=None,
                started_at=started_at,
                finished_at=finished_at,
                success=False,
                message=message,
            )
            self._update_status(
                manual_action_running=False,
                latest_manual_action=result.model_dump(),
                latest_reason=message,
                latest_error=message,
            )
            record_scale_event(
                source="manual",
                mode=result.mode,
                direction=result.direction,
                target=result.target,
                success=False,
                reason=result.message,
                timestamp=result.finished_at,
            )
            raise
        finally:
            self._manual_lock.release()

    def _run_loop(self) -> None:
        self._seed_history()
        while not self._stop_event.is_set():
            try:
                self._run_once()
            except Exception as exc:
                self._update_status(state="error", latest_error=str(exc), latest_reason="Autoscaler loop failed.")
            self._stop_event.wait(LOOP_INTERVAL_SECONDS)

    def _seed_history(self) -> None:
        try:
            end = int(time.time())
            start = end - WINDOW_SIZE * 60
            series = fetch_prometheus_features(start=start, end=end, step=60)
            points = self._align_local(series)
            self.history_buffer = points[-WINDOW_SIZE:]
            self._update_status(
                history_length=len(self.history_buffer),
                state="warming_up" if len(self.history_buffer) < WINDOW_SIZE else "running",
                latest_reason=f"Seeded {len(self.history_buffer)}/{WINDOW_SIZE} history points from Prometheus.",
            )
        except Exception as exc:
            self._update_status(state="warming_up", latest_error=str(exc), latest_reason="Unable to seed history.")

    def _run_once(self) -> None:
        end = int(time.time())
        series = fetch_prometheus_features(start=end - 60, end=end, step=60)
        points = self._align_local(series)
        if not points:
            self._update_status(state="warming_up", latest_reason="No latest Prometheus point available.")
            return

        latest = points[-1]
        self.history_buffer.append(latest)
        self.history_buffer = self.history_buffer[-WINDOW_SIZE:]

        decision_metrics = fetch_prometheus_decision_metrics()
        current_workers = int(decision_metrics.get("current_workers", 0))
        current_cpu_usage = float(decision_metrics.get("current_cpu_usage", 0.0))
        running_pods = int(decision_metrics.get("running_pods", 0))
        pending_pods = int(float(latest["pending_pods"]))
        cpu_req = float(latest["cpu_req"])

        if len(self.history_buffer) < WINDOW_SIZE:
            self._update_status(
                state="warming_up",
                history_length=len(self.history_buffer),
                current_workers=current_workers,
                pending_pods=pending_pods,
                current_cpu_req=cpu_req,
                current_cpu_usage=current_cpu_usage,
                running_pods=running_pods,
                latest_run_at=utc_now(),
                latest_reason=f"Collecting history for AI model ({len(self.history_buffer)}/{WINDOW_SIZE}).",
            )
            return

        registry = ModelRegistry()
        self.mode = get_autoscaler_mode()
        self.active_model = get_active_model()
        predictions = registry.predict_series(self.active_model, self.history_buffer)
        prediction = predictions[-1] if predictions else None
        if prediction is None:
            self._update_status(
                state="model_unavailable",
                history_length=len(self.history_buffer),
                latest_prediction=None,
                latest_run_at=utc_now(),
                latest_reason="Active model has not produced a prediction.",
            )
            return

        action, reason = self._engine.decide(
            predicted_cores=prediction,
            current_workers=current_workers,
            pending_pods=pending_pods,
            current_cpu_usage=current_cpu_usage,
            current_cpu_req=cpu_req,
        )
        decision = map_engine_action(action)
        action_at = self._apply_action(action, current_workers)

        self._update_status(
            state="running",
            history_length=len(self.history_buffer),
            latest_prediction=prediction,
            latest_action=action,
            latest_decision=decision,
            latest_reason=reason,
            latest_error=None,
            latest_run_at=utc_now(),
            latest_action_at=action_at,
            current_workers=current_workers,
            pending_pods=pending_pods,
            current_cpu_req=cpu_req,
            current_cpu_usage=current_cpu_usage,
            running_pods=running_pods,
        )

    def _apply_action(self, action: str, current_workers: int) -> str | None:
        if action == "DO_NOTHING":
            return None
        if self.mode != "ai":
            return None
        if not self.autoscale_enabled or not self.actuator_enabled or not self._node_manager:
            return None
        direction = "scale_out" if action == "SCALE_OUT" else "scale_in"
        target = self._select_worker_target(direction, current_workers)
        if not target:
            return None
        success = False
        if action == "SCALE_OUT":
            success = bool(self._node_manager.scale_up(target))
        if action == "SCALE_IN":
            success = bool(self._node_manager.scale_down(target))
        finished_at = utc_now()
        record_scale_event(
            source="auto",
            mode="ai",
            direction=direction,
            target=target,
            success=success,
            reason=(
                f"AI auto {direction.replace('_', ' ')} completed for {target}."
                if success
                else f"AI auto {direction.replace('_', ' ')} failed for {target}."
            ),
            timestamp=finished_at,
        )
        if success:
            return finished_at
        return None

    def _manual_scale_ai(self, direction: str, started_at: str) -> ManualScaleResult:
        if not self.autoscale_enabled:
            raise ManualScaleError(400, "AI autoscaler is disabled by AUTOSCALER_ENABLED=false")
        if not self.actuator_enabled:
            raise ManualScaleError(400, "AI actuator is disabled by AUTOSCALER_ACTUATOR_ENABLED=false")
        if not self._node_manager:
            self._node_manager = self._load_node_manager()
        if not self._node_manager:
            raise ManualScaleError(400, "NodeManager is unavailable")

        target = self._select_worker_target(direction, 0)
        if not target:
            if direction == "scale_out":
                raise ManualScaleError(400, f"Target worker {SCALE_TARGET_WORKER_IP} is already joined")
            raise ManualScaleError(400, f"Target worker {SCALE_TARGET_WORKER_IP} is not joined")

        success = (
            self._node_manager.scale_up(target)
            if direction == "scale_out"
            else self._node_manager.scale_down(target)
        )
        finished_at = utc_now()
        message = (
            f"AI manual {direction.replace('_', ' ')} completed for {target}."
            if success
            else f"AI manual {direction.replace('_', ' ')} failed for {target}."
        )
        return ManualScaleResult(
            direction=direction,
            mode="ai",
            target=target,
            started_at=started_at,
            finished_at=finished_at,
            success=success,
            message=message,
        )

    def _manual_scale_ca(self, direction: str, started_at: str) -> ManualScaleResult:
        from .ca_runner import ca_runner

        if not self._node_manager:
            self._node_manager = self._load_node_manager()
        scale_out_target = self._select_worker_target("scale_out", 0) if direction == "scale_out" else None
        if direction == "scale_out" and not scale_out_target:
            raise ManualScaleError(400, f"Target worker {SCALE_TARGET_WORKER_IP} is already joined")
        try:
            ca_result = ca_runner.manual_scale(
                direction=direction,
                started_at=started_at,
                scale_out_target=scale_out_target,
            )
            return ManualScaleResult(**ca_result.model_dump())
        except RuntimeError as exc:
            raise ManualScaleError(400, str(exc)) from exc

    def _select_worker_target(self, direction: str, current_workers: int) -> str | None:
        if direction == "scale_out":
            if self._node_manager and hasattr(self._node_manager, "can_scale_up"):
                return SCALE_TARGET_WORKER_IP if self._node_manager.can_scale_up(SCALE_TARGET_WORKER_IP) else None
            return SCALE_TARGET_WORKER_IP
        if direction == "scale_in":
            if SCALE_TARGET_WORKER_IP in PROTECTED_WORKER_IPS:
                return None
            if self._node_manager and hasattr(self._node_manager, "can_scale_down"):
                return SCALE_TARGET_WORKER_IP if self._node_manager.can_scale_down(SCALE_TARGET_WORKER_IP) else None
        return None

    def _load_node_manager(self) -> Any | None:
        node_manager_path = Path(__file__).resolve().parents[1] / "Shared_Modules" / "NodeManager.py"
        if not node_manager_path.exists():
            return None
        spec = importlib.util.spec_from_file_location("node_manager", node_manager_path)
        if not spec or not spec.loader:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.NodeManager()

    def _align_local(self, series: dict[str, list[tuple[int, float]]]) -> list[dict[str, float | str]]:
        timestamps = sorted({timestamp for values in series.values() for timestamp, _ in values})
        value_maps = {
            feature: {timestamp: value for timestamp, value in values}
            for feature, values in series.items()
        }
        aligned: list[dict[str, float | str]] = []
        for timestamp in timestamps:
            point = {"timestamp": datetime.fromtimestamp(timestamp, timezone.utc).isoformat()}
            for feature in FEATURE_ORDER:
                point[feature] = value_maps.get(feature, {}).get(timestamp, 0.0)
            aligned.append(point)
        return aligned

    def _update_status(self, **updates: Any) -> None:
        with self._lock:
            current = self._status.model_dump()
            current.update(updates)
            mode = current.get("mode", self.mode)
            ai_active = mode == "ai" and self.autoscale_enabled and self.actuator_enabled
            current["autoscale_enabled"] = self.autoscale_enabled
            current["actuator_enabled"] = self.actuator_enabled
            current["actuator_available"] = self._node_manager is not None
            current["mode"] = mode
            current["ai_actuator_state"] = "active" if ai_active else "monitor_only"
            current["active_model"] = self.active_model
            self._status = AutoscalerStatus(**current)

    def attach_ca_status(self, ca_status: Any) -> None:
        self._update_status(
            ca_runner_state=ca_status.state,
            ca_runner_enabled=ca_status.enabled,
            ca_runner_pid=ca_status.pid,
            ca_runner_error=ca_status.last_error,
        )


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def manual_action_name(direction: str) -> str:
    return "MANUAL_SCALE_OUT" if direction == "scale_out" else "MANUAL_SCALE_IN"


autoscaler_service = AutoscalerService()
