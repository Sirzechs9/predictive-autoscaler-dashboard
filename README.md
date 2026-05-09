# Predictive Autoscaler Control Plane

Phase 1 starts with system-admin authentication for the Kubernetes predictive autoscaler dashboard.

## Development

### API

```bash
/opt/homebrew/bin/python3.12 -m venv .venv312
source .venv312/bin/activate
pip install -r apps/api/requirements.txt
uvicorn app.main:app --reload --app-dir apps/api
```

The API seeds a default admin on first boot:

- Email: `admin@example.com`
- Password: `admin12345`

Override these with `ADMIN_EMAIL` and `ADMIN_PASSWORD`.

Dashboard configuration:

- `PROMETHEUS_URL`: Prometheus base URL, defaults to `http://10.35.29.108:30002`
- `ACTIVE_MODEL`: one of `pattern1`, `pattern2`, `pattern3`, `pattern4`; defaults to `pattern2`
- `MODEL_PATTERN1_PATH`, `MODEL_PATTERN2_PATH`, `MODEL_PATTERN3_PATH`, `MODEL_PATTERN4_PATH`: optional explicit Keras `.h5` or `.keras` paths
- default model path: `apps/api/models/patternN/PatternN_LSTM_Model.keras`
- input feature order: `cpu_req`, `cpu_cap`, `mem_req`, `mem_cap`, `pending_pods`
- model inputs match `PredictorMulti.py`: CPU values are cores, memory values are GiB, and node capacity uses Kubernetes node capacity rather than allocatable.
- Keras model verification uses the Python 3.12 `.venv312` environment.

Prometheus query env overrides are also supported with `PROMQL_CPU_REQ`, `PROMQL_CPU_CAP`, `PROMQL_MEM_REQ`, `PROMQL_MEM_CAP`, and `PROMQL_PENDING_PODS`.

Autoscaler configuration:

- The backend starts the autoscaler loop on API startup.
- `AUTOSCALER_ENABLED=true` by default.
- `AUTOSCALER_ACTUATOR_ENABLED=true` by default. Set it to `false` for safe local verification without running `join-node.sh` or `kick-node.sh`; the dashboard will show this as Safe mode.
- The real actuator is expected at `apps/api/Shared_Modules/NodeManager.py`, with helper scripts in the same folder.
- The loop uses Pattern 2 by default and stores a single long-lived `DecisionEngine` instance so cooldown state does not reset on dashboard refresh.

### Web

```bash
npm install
npm run dev
```

The frontend expects the API at `http://localhost:8000`. Override with `VITE_API_BASE_URL`.
