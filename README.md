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

Remote control-plane execution:

Use this when the dashboard/API runs on your laptop, while real Kubernetes scale commands must execute on the master/control-plane VM. Prometheus can stay on the master node; the API only reads Prometheus over NodePort and sends actuator commands to the master over SSH.

```bash
export PROMETHEUS_URL=http://10.35.29.108:30002
export REMOTE_CONTROL_PLANE_ENABLED=true
export CONTROL_PLANE_HOST=10.35.29.108
export CONTROL_PLANE_SSH_USER=<your-master-ssh-user>
export WORKER_SSH_USER=testuser
export WORKER_SSH_OPTIONS="-o StrictHostKeyChecking=no"
export REMOTE_KUBECONFIG=/etc/kubernetes/admin.conf
export SCALE_TARGET_WORKER_IP=10.35.29.110
export PROTECTED_WORKER_IPS=10.35.29.109
export CA_STANDBY_WORKERS=10.35.29.110
export AUTOSCALER_ACTUATOR_ENABLED=true
export CA_RUNNER_ENABLED=true

.venv312/bin/uvicorn app.main:app --app-dir apps/api --host 0.0.0.0 --port 8000
```

Requirements for remote execution:

- Your laptop must be able to SSH to the master without an interactive password prompt.
- The master user must be allowed to run `kubectl` with `REMOTE_KUBECONFIG`, and `sudo -n kubeadm token create --print-join-command`.
- The master must be able to SSH to standby workers such as `10.35.29.110` for join/reset commands.
- Worker sudoers must allow the commands used by `join-node.sh` and `kick-node.sh` with `sudo -n`, so scaling fails fast instead of hanging on a password prompt.
- AI mode manual/auto scale streams the local `join-node.sh` and `kick-node.sh` to the master over SSH.
- CA mode runs its CA-style loop locally inside the API process, fetches cluster state through remote `kubectl`, and streams the same scripts to the master only when it needs to scale.
- The repo does not need to exist on the master for either AI mode or CA mode.
- Demo scaling is locked to one elastic worker by default: base worker `10.35.29.109` is protected, and only `10.35.29.110` can be joined or kicked.
- Optional CA tuning envs: `CA_CHECK_INTERVAL_SECONDS`, `CA_PENDING_THRESHOLD`, `CA_LOW_CPU_THRESHOLD`, `CA_LOW_CPU_STABLE`, `CA_STANDBY_WORKERS`, and `CA_PROTECTED_NODES`.

For a safe dry run, set `AUTOSCALER_ACTUATOR_ENABLED=false` and `CA_RUNNER_ENABLED=false`; the dashboard still monitors Prometheus and model output.

### Web

```bash
npm install
npm run dev
```

The frontend expects the API at `http://localhost:8000`. Override with `VITE_API_BASE_URL`.
