from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, EmailStr

from .alerts import (
    AlertRulePayload,
    AlertRuleResponse,
    AlertEventResponse,
    AlertsOverview,
    TestEmailRequest,
    TestEmailResponse,
    alert_evaluator,
    build_alerts_overview,
    create_rule,
    delete_rule,
    get_events,
    send_test_email,
    update_rule,
)
from .auth import create_access_token, decode_access_token, verify_password
from .autoscaler import AutoscalerStatus, ManualScaleError, ManualScaleResult, autoscaler_service
from .ca_runner import ca_runner
from .dashboard import DashboardOverview, MODEL_KEYS, MODEL_LABELS, ModelRegistry, build_dashboard_overview
from .db import get_active_model, get_autoscaler_mode, get_connection, init_db, set_active_model, set_autoscaler_mode
from .monitoring import MonitoringOverview, MonitoringQueryRequest, MonitoringQueryResponse, build_monitoring_overview, run_promql_query


app = FastAPI(title="Predictive Autoscaler API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class UserResponse(BaseModel):
    id: int
    email: EmailStr
    name: str
    role: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class ActiveModelRequest(BaseModel):
    model: str


class AvailableModelResponse(BaseModel):
    key: str
    name: str
    ready: bool
    active: bool
    reason: str | None = None


class ActiveModelResponse(BaseModel):
    active_model: str
    models: list[AvailableModelResponse]


class AutoscalerModeRequest(BaseModel):
    mode: str


class ManualScaleRequest(BaseModel):
    direction: str


class AutoscalerModeResponse(BaseModel):
    mode: str
    ai_actuator_state: str
    ca_runner_state: str
    ca_runner_enabled: bool
    ca_runner_pid: int | None
    ca_runner_error: str | None


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    autoscaler_service.start()
    alert_evaluator.start()
    mode = get_autoscaler_mode()
    autoscaler_service.set_mode(mode)
    ca_runner.apply_mode(mode)


@app.on_event("shutdown")
def on_shutdown() -> None:
    alert_evaluator.stop()
    ca_runner.stop()
    autoscaler_service.stop()


def get_current_user(
    authorization: Annotated[str | None, Header()] = None,
) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
        )

    token = authorization.split(" ", 1)[1]
    payload = decode_access_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    with get_connection() as connection:
        user = connection.execute(
            "SELECT id, email, name, role FROM users WHERE id = ?",
            (payload.get("sub"),),
        ).fetchone()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User no longer exists",
        )
    return dict(user)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/auth/login", response_model=LoginResponse)
def login(payload: LoginRequest) -> LoginResponse:
    with get_connection() as connection:
        user = connection.execute(
            "SELECT id, email, name, role, password_hash FROM users WHERE email = ?",
            (payload.email.lower(),),
        ).fetchone()

    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    user_response = UserResponse(
        id=user["id"],
        email=user["email"],
        name=user["name"],
        role=user["role"],
    )
    token = create_access_token({"sub": user["id"], "role": user["role"]})
    return LoginResponse(access_token=token, user=user_response)


@app.get("/api/auth/me", response_model=UserResponse)
def me(current_user: Annotated[dict, Depends(get_current_user)]) -> UserResponse:
    return UserResponse(**current_user)


@app.get("/api/dashboard/overview", response_model=DashboardOverview)
def dashboard_overview(
    current_user: Annotated[dict, Depends(get_current_user)],
    window: str = "120m",
) -> DashboardOverview:
    return build_dashboard_overview(window=window)


@app.get("/api/monitoring/overview", response_model=MonitoringOverview)
def monitoring_overview(
    current_user: Annotated[dict, Depends(get_current_user)],
    window: str = "120m",
    step: int = 60,
) -> MonitoringOverview:
    return build_monitoring_overview(window=window, step=step)


@app.post("/api/monitoring/query", response_model=MonitoringQueryResponse)
def monitoring_query(
    payload: MonitoringQueryRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> MonitoringQueryResponse:
    return run_promql_query(payload)


@app.get("/api/alerts/overview", response_model=AlertsOverview)
def alerts_overview(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> AlertsOverview:
    return build_alerts_overview()


@app.get("/api/alerts/rules", response_model=list[AlertRuleResponse])
def alert_rules(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> list[AlertRuleResponse]:
    return build_alerts_overview().rules


@app.post("/api/alerts/rules", response_model=AlertRuleResponse)
def create_alert_rule_endpoint(
    payload: AlertRulePayload,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> AlertRuleResponse:
    return create_rule(payload)


@app.put("/api/alerts/rules/{rule_id}", response_model=AlertRuleResponse)
def update_alert_rule_endpoint(
    rule_id: int,
    payload: AlertRulePayload,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> AlertRuleResponse:
    return update_rule(rule_id, payload)


@app.delete("/api/alerts/rules/{rule_id}")
def delete_alert_rule_endpoint(
    rule_id: int,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> dict[str, bool]:
    return delete_rule(rule_id)


@app.get("/api/alerts/events", response_model=list[AlertEventResponse])
def alert_events(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> list[AlertEventResponse]:
    return get_events()


@app.post("/api/alerts/test-email", response_model=TestEmailResponse)
def alert_test_email(
    payload: TestEmailRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> TestEmailResponse:
    return send_test_email(payload)


@app.get("/api/models/active", response_model=ActiveModelResponse)
def get_active_model_endpoint(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> ActiveModelResponse:
    return build_active_model_response()


@app.put("/api/models/active", response_model=ActiveModelResponse)
def update_active_model_endpoint(
    payload: ActiveModelRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> ActiveModelResponse:
    if get_autoscaler_mode() == "ca":
        raise HTTPException(status_code=400, detail="Model selection is disabled while CA mode is active")

    model = payload.model
    if model not in MODEL_KEYS:
        raise HTTPException(status_code=400, detail="model must be one of pattern1, pattern2, pattern3, pattern4")

    registry = ModelRegistry()
    if not registry.model_ready(model):
        reason = registry.model_error(model) or "Model is unavailable"
        raise HTTPException(status_code=400, detail=f"Cannot activate {model}: {reason}")

    set_active_model(model)
    autoscaler_service.set_active_model(model)
    return build_active_model_response()


@app.get("/api/autoscaler/mode", response_model=AutoscalerModeResponse)
def get_autoscaler_mode_endpoint(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> AutoscalerModeResponse:
    return build_autoscaler_mode_response()


@app.put("/api/autoscaler/mode", response_model=AutoscalerModeResponse)
def update_autoscaler_mode_endpoint(
    payload: AutoscalerModeRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> AutoscalerModeResponse:
    mode = payload.mode
    if mode not in {"ai", "ca"}:
        raise HTTPException(status_code=400, detail="mode must be ai or ca")
    set_autoscaler_mode(mode)
    autoscaler_service.set_mode(mode)
    ca_runner.apply_mode(mode)
    return build_autoscaler_mode_response()


@app.get("/api/autoscaler/status", response_model=AutoscalerStatus)
def autoscaler_status(current_user: Annotated[dict, Depends(get_current_user)]) -> AutoscalerStatus:
    return autoscaler_service.status()


@app.post("/api/autoscaler/manual-scale", response_model=ManualScaleResult)
def manual_scale(
    payload: ManualScaleRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> ManualScaleResult:
    try:
        return autoscaler_service.manual_scale(payload.direction)
    except ManualScaleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def build_active_model_response() -> ActiveModelResponse:
    active_model = get_active_model()
    registry = ModelRegistry()
    models = []
    for key in MODEL_KEYS:
        ready = registry.model_ready(key)
        models.append(
            AvailableModelResponse(
                key=key,
                name=MODEL_LABELS[key],
                ready=ready,
                active=key == active_model,
                reason=None if ready else registry.model_error(key),
            )
        )
    return ActiveModelResponse(active_model=active_model, models=models)


def build_autoscaler_mode_response() -> AutoscalerModeResponse:
    mode = get_autoscaler_mode()
    autoscaler_status = autoscaler_service.status()
    ca_status = ca_runner.status()
    return AutoscalerModeResponse(
        mode=mode,
        ai_actuator_state=autoscaler_status.ai_actuator_state,
        ca_runner_state=ca_status.state,
        ca_runner_enabled=ca_status.enabled,
        ca_runner_pid=ca_status.pid,
        ca_runner_error=ca_status.last_error,
    )
