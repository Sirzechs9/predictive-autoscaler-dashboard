from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, EmailStr

from .auth import create_access_token, decode_access_token, verify_password
from .autoscaler import AutoscalerStatus, autoscaler_service
from .dashboard import DashboardOverview, MODEL_KEYS, MODEL_LABELS, ModelRegistry, build_dashboard_overview
from .db import get_active_model, get_connection, init_db, set_active_model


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


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    autoscaler_service.start()


@app.on_event("shutdown")
def on_shutdown() -> None:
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
    window: str = "60m",
) -> DashboardOverview:
    return build_dashboard_overview(window=window)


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


@app.get("/api/autoscaler/status", response_model=AutoscalerStatus)
def autoscaler_status(current_user: Annotated[dict, Depends(get_current_user)]) -> AutoscalerStatus:
    return autoscaler_service.status()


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
