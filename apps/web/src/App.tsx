import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { AlertCondition, AlertRule, AlertRulePayload, AlertsOverview, AutoscalerMode, createAlertRule, DashboardOverview, Decision, deleteAlertRule, getAlertsOverview, getDashboardOverview, getMe, getMonitoringOverview, login, manualScale, ManualScaleDirection, ManualScaleResponse, MonitoringOverview, MonitoringPanel, MonitoringQueryResponse, MonitoringSeries, runMonitoringQuery, setActiveModel, setAutoscalerMode, testAlertEmail, updateAlertRule, User } from "./api";

const TOKEN_KEY = "predictive-autoscaler-token";
const DASHBOARD_WINDOW = "120m";
const DASHBOARD_REFRESH_MS = 30_000;
const MONITORING_REFRESH_MS = 30_000;
const SCALE_TARGET_WORKER_IP = "10.35.29.110";
const MONITORING_RANGES = ["30m", "1h", "2h", "6h", "24h"];
const ALERT_CONDITIONS: Array<{ key: AlertCondition; label: string; needsThreshold: boolean; unit: string }> = [
  { key: "pending_pods_gt", label: "Pending pods greater than", needsThreshold: true, unit: "pods" },
  { key: "cpu_request_utilization_gt", label: "CPU request utilization greater than", needsThreshold: true, unit: "%" },
  { key: "memory_request_utilization_gt", label: "Memory request utilization greater than", needsThreshold: true, unit: "%" },
  { key: "cpu_usage_gt", label: "CPU usage greater than", needsThreshold: true, unit: "%" },
  { key: "ai_recommendation_scale_up", label: "AI recommends scale up", needsThreshold: false, unit: "state" },
  { key: "custom_promql_gt", label: "Custom PromQL greater than", needsThreshold: true, unit: "value" },
];
const PATTERN_COLORS = {
  pattern1_prediction: "#7c4dff",
  pattern2_prediction: "#f0b429",
  pattern3_prediction: "#2c6fbb",
  pattern4_prediction: "#c14343",
};
const PATTERN_CHARTS = [
  { key: "pattern1", dataKey: "pattern1_prediction", name: "Pattern 1", color: PATTERN_COLORS.pattern1_prediction },
  { key: "pattern2", dataKey: "pattern2_prediction", name: "Pattern 2", color: PATTERN_COLORS.pattern2_prediction },
  { key: "pattern3", dataKey: "pattern3_prediction", name: "Pattern 3", color: PATTERN_COLORS.pattern3_prediction },
  { key: "pattern4", dataKey: "pattern4_prediction", name: "Pattern 4", color: PATTERN_COLORS.pattern4_prediction },
];

type SessionState =
  | { status: "loading"; user: null; token: null }
  | { status: "anonymous"; user: null; token: null }
  | { status: "authenticated"; user: User; token: string };

type ActiveView = "overview" | "monitoring" | "alerts";

function App() {
  const [session, setSession] = useState<SessionState>({
    status: "loading",
    user: null,
    token: null,
  });

  useEffect(() => {
    const token = localStorage.getItem(TOKEN_KEY);
    if (!token) {
      setSession({ status: "anonymous", user: null, token: null });
      return;
    }

    getMe(token)
      .then((user) => setSession({ status: "authenticated", user, token }))
      .catch(() => {
        localStorage.removeItem(TOKEN_KEY);
        setSession({ status: "anonymous", user: null, token: null });
      });
  }, []);

  const actions = useMemo(
    () => ({
      async signIn(email: string, password: string) {
        const result = await login(email, password);
        localStorage.setItem(TOKEN_KEY, result.access_token);
        setSession({
          status: "authenticated",
          user: result.user,
          token: result.access_token,
        });
      },
      signOut() {
        localStorage.removeItem(TOKEN_KEY);
        setSession({ status: "anonymous", user: null, token: null });
      },
    }),
    [],
  );

  if (session.status === "loading") {
    return <LoadingScreen />;
  }

  if (session.status === "anonymous") {
    return <LoginScreen onSignIn={actions.signIn} />;
  }

  return <DashboardShell token={session.token} user={session.user} onSignOut={actions.signOut} />;
}

function LoadingScreen() {
  return (
    <main className="loading-screen">
      <div className="loading-mark" />
      <p>Checking admin session</p>
    </main>
  );
}

function LoginScreen({ onSignIn }: { onSignIn: (email: string, password: string) => Promise<void> }) {
  const [email, setEmail] = useState("admin@example.com");
  const [password, setPassword] = useState("admin12345");
  const [error, setError] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setIsSubmitting(true);

    try {
      await onSignIn(email, password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to sign in");
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <main className="auth-page">
      <section className="auth-panel">
        <div className="brand-row">
          <span className="brand-mark">PA</span>
          <div>
            <p className="brand-name">Predictive Autoscaler</p>
            <p className="brand-subtitle">System administrator console</p>
          </div>
        </div>

        <div className="auth-copy">
          <h1>Sign in to manage cluster readiness</h1>
          <p>
            Access the control plane for predictive node scaling, model governance,
            monitoring, and alert routing.
          </p>
        </div>

        <form className="login-form" onSubmit={handleSubmit}>
          <label>
            Email
            <input
              autoComplete="email"
              name="email"
              onChange={(event) => setEmail(event.target.value)}
              required
              type="email"
              value={email}
            />
          </label>

          <label>
            Password
            <input
              autoComplete="current-password"
              name="password"
              onChange={(event) => setPassword(event.target.value)}
              required
              type="password"
              value={password}
            />
          </label>

          {error ? <p className="form-error">{error}</p> : null}

          <button disabled={isSubmitting} type="submit">
            {isSubmitting ? "Signing in..." : "Sign in"}
          </button>
        </form>
      </section>

      <section className="auth-visual" aria-label="Autoscaler authentication summary">
        <div className="status-card">
          <div className="status-card-header">
            <span>Cluster Access</span>
            <strong>Admin only</strong>
          </div>
          <div className="node-grid">
            {Array.from({ length: 24 }).map((_, index) => (
              <span className={index % 7 === 0 ? "node pending" : "node"} key={index} />
            ))}
          </div>
          <div className="signal-row">
            <span>Auth service</span>
            <strong>JWT protected</strong>
          </div>
          <div className="signal-row">
            <span>Model control</span>
            <strong>Locked</strong>
          </div>
          <div className="signal-row">
            <span>Alert routing</span>
            <strong>Locked</strong>
          </div>
        </div>
      </section>
    </main>
  );
}

function DashboardShell({ token, user, onSignOut }: { token: string; user: User; onSignOut: () => void }) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [activeView, setActiveView] = useState<ActiveView>("overview");

  useEffect(() => {
    if (!menuOpen) return;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setMenuOpen(false);
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [menuOpen]);

  const viewCopy = {
    overview: { eyebrow: "Predictive overview", title: "Cluster readiness dashboard" },
    monitoring: { eyebrow: "Prometheus monitoring", title: "Cluster monitoring" },
    alerts: { eyebrow: "Alert routing", title: "Notifications" },
  }[activeView];

  return (
    <main className="dashboard-shell">
      <NavigationDrawer
        activeView={activeView}
        isOpen={menuOpen}
        onClose={() => setMenuOpen(false)}
        onSelect={(view) => {
          setActiveView(view);
          setMenuOpen(false);
        }}
        onSignOut={onSignOut}
      />

      <section className="dashboard-main">
        <header className="topbar">
          <div className="topbar-title">
            <button className="menu-button" onClick={() => setMenuOpen(true)} type="button" aria-label="Open navigation menu">
              <span />
              <span />
              <span />
            </button>
            <div>
              <p className="eyebrow">{viewCopy.eyebrow}</p>
              <h1>{viewCopy.title}</h1>
            </div>
          </div>
          <div className="user-menu">
            <span>{user.name}</span>
          </div>
        </header>

        {activeView === "overview" ? <OverviewDashboard token={token} /> : null}
        {activeView === "monitoring" ? <MonitoringDashboard token={token} /> : null}
        {activeView === "alerts" ? <AlertsDashboard token={token} /> : null}
      </section>
    </main>
  );
}

function NavigationDrawer({
  activeView,
  isOpen,
  onClose,
  onSelect,
  onSignOut,
}: {
  activeView: ActiveView;
  isOpen: boolean;
  onClose: () => void;
  onSelect: (view: ActiveView) => void;
  onSignOut: () => void;
}) {
  return (
    <div className={`drawer-layer ${isOpen ? "open" : ""}`} aria-hidden={!isOpen}>
      <button className="drawer-backdrop" onClick={onClose} type="button" aria-label="Close navigation menu" />
      <aside className="drawer-panel" role="dialog" aria-modal="true" aria-label="Navigation menu">
        <div className="drawer-header">
          <div className="brand-row">
            <span className="brand-mark">PA</span>
            <div>
              <p className="brand-name">Predictive Autoscaler</p>
              <p className="brand-subtitle">Control console</p>
            </div>
          </div>
          <button className="drawer-close" onClick={onClose} type="button" aria-label="Close navigation menu">Close</button>
        </div>
        <nav className="drawer-nav">
          <button className={activeView === "overview" ? "active" : ""} onClick={() => onSelect("overview")} type="button">Overview</button>
          <button className={activeView === "monitoring" ? "active" : ""} onClick={() => onSelect("monitoring")} type="button">Monitoring</button>
          <button className={activeView === "alerts" ? "active" : ""} onClick={() => onSelect("alerts")} type="button">Alerts</button>
        </nav>
        <button className="drawer-signout" onClick={onSignOut} type="button">Sign out</button>
      </aside>
    </div>
  );
}

function OverviewDashboard({ token }: { token: string }) {
  const [dashboard, setDashboard] = useState<DashboardOverview | null>(null);
  const [error, setError] = useState("");
  const [isLoading, setIsLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [refreshError, setRefreshError] = useState("");
  const isMountedRef = useRef(false);
  const hasDashboardRef = useRef(false);
  const inFlightRef = useRef(false);
  const [modelError, setModelError] = useState("");
  const [switchingModel, setSwitchingModel] = useState("");
  const [modeError, setModeError] = useState("");
  const [switchingMode, setSwitchingMode] = useState("");
  const [manualError, setManualError] = useState("");
  const [manualResult, setManualResult] = useState<ManualScaleResponse | null>(null);
  const [manualDirection, setManualDirection] = useState<ManualScaleDirection | "">("");
  const [confirmDirection, setConfirmDirection] = useState<ManualScaleDirection | "">("");

  const refreshDashboard = useCallback(
    async ({ silent = false, force = false }: { silent?: boolean; force?: boolean } = {}) => {
      if (inFlightRef.current && !force) return;
      inFlightRef.current = true;
      if (!silent) {
        setIsLoading(true);
        setError("");
      }

      try {
        const data = await getDashboardOverview(token, DASHBOARD_WINDOW);
        if (!isMountedRef.current) return;
        hasDashboardRef.current = true;
        setDashboard(data);
        setLastUpdated(new Date());
        setRefreshError("");
        setError("");
      } catch (err) {
        if (!isMountedRef.current) return;
        const message = err instanceof Error ? err.message : "Unable to load dashboard";
        if (!silent || !hasDashboardRef.current) {
          setError(message);
        } else {
          setRefreshError(message);
        }
      } finally {
        inFlightRef.current = false;
        if (isMountedRef.current && !silent) setIsLoading(false);
      }
    },
    [token],
  );

  useEffect(() => {
    isMountedRef.current = true;
    hasDashboardRef.current = false;
    void refreshDashboard({ silent: false, force: true });
    const intervalId = window.setInterval(() => {
      void refreshDashboard({ silent: true });
    }, DASHBOARD_REFRESH_MS);

    return () => {
      isMountedRef.current = false;
      window.clearInterval(intervalId);
    };
  }, [refreshDashboard]);

  async function handleModelSelect(modelKey: string) {
    if (!dashboard || modelKey === dashboard.summary.active_model || switchingModel) return;
    if (dashboard.autoscaler?.mode === "ca") {
      setModelError("Model selection is disabled while CA mode is active.");
      return;
    }
    setModelError("");
    setSwitchingModel(modelKey);
    try {
      await setActiveModel(token, modelKey);
      await refreshDashboard({ silent: true, force: true });
    } catch (err) {
      setModelError(err instanceof Error ? err.message : "Unable to change active model");
    } finally {
      setSwitchingModel("");
    }
  }

  async function handleModeSelect(mode: AutoscalerMode) {
    if (!dashboard || dashboard.autoscaler?.mode === mode || switchingMode) return;
    setModeError("");
    setSwitchingMode(mode);
    try {
      await setAutoscalerMode(token, mode);
      await refreshDashboard({ silent: true, force: true });
    } catch (err) {
      setModeError(err instanceof Error ? err.message : "Unable to change autoscaler mode");
    } finally {
      setSwitchingMode("");
    }
  }

  async function handleManualScale(direction: ManualScaleDirection) {
    if (!dashboard || manualDirection) return;
    setManualError("");
    setManualResult(null);
    setManualDirection(direction);
    setConfirmDirection("");
    try {
      const result = await manualScale(token, direction);
      setManualResult(result);
      await refreshDashboard({ silent: true, force: true });
    } catch (err) {
      setManualError(err instanceof Error ? err.message : "Unable to run manual scale action");
    } finally {
      setManualDirection("");
    }
  }

  if (isLoading) {
    return (
      <section className="dashboard-state">
        <div className="loading-mark" />
        <p>Loading Prometheus metrics and model forecasts</p>
      </section>
    );
  }

  if (error) {
    return (
      <section className="dashboard-state error-state">
        <span>Prometheus or model data is unavailable</span>
        <h2>{error}</h2>
        <p>
          Configure <strong>PROMETHEUS_URL</strong> for the API and place Keras models in
          <strong> apps/api/models</strong> or set model path environment variables.
        </p>
      </section>
    );
  }

  if (!dashboard || dashboard.series.length === 0) {
    return (
      <section className="dashboard-state">
        <h2>No metrics in this window</h2>
        <p>Prometheus responded, but there are no aligned data points for the last 2 hours.</p>
      </section>
    );
  }

  const latest = dashboard.summary;
  const activeModel = dashboard.models.find((model) => model.active);
  const chartData = dashboard.series.map((point) => ({
    ...point,
    timeLabel: formatTime(point.timestamp),
  }));
  const autoscaler = dashboard.autoscaler;
  const mode = autoscaler?.mode ?? "ai";
  const isCaMode = mode === "ca";
  const manualDisabledReason = manualScaleDisabledReason(autoscaler);
  const isManualBusy = Boolean(manualDirection) || Boolean(autoscaler?.manual_action_running);
  const manualDisabled = Boolean(manualDisabledReason) || isManualBusy || Boolean(switchingMode);

  return (
    <div className="overview-dashboard">
      {refreshError ? (
        <div className="refresh-banner" role="status">
          Live refresh failed. Showing the latest cached dashboard data. {refreshError}
        </div>
      ) : null}

      <section className="dashboard-panel mode-panel">
        <div className="panel-heading compact">
          <div>
            <span>Autoscaler mode</span>
            <h2>{isCaMode ? "CA actuator active" : "AI actuator active"}</h2>
          </div>
          <span className="unit-pill">{lastUpdated ? `Live · ${formatRefreshTime(lastUpdated)}` : "Live"}</span>
        </div>
        <div className="mode-selector" aria-label="Select autoscaler mode">
          <button
            className={mode === "ai" ? "active" : ""}
            disabled={Boolean(switchingMode)}
            onClick={() => handleModeSelect("ai")}
            type="button"
          >
            {switchingMode === "ai" ? "Switching..." : "AI predictive model"}
          </button>
          <button
            className={mode === "ca" ? "active" : ""}
            disabled={Boolean(switchingMode)}
            onClick={() => handleModeSelect("ca")}
            type="button"
          >
            {switchingMode === "ca" ? "Switching..." : "CA"}
          </button>
        </div>
        {modeError ? <p className="model-error">{modeError}</p> : null}
        <p className="mode-note">
          {isCaMode
            ? "CA runs as a local backend loop and actuates the elastic worker through the master node. AI predictions stay visible for monitoring."
            : "AI can actuate through NodeManager. CA runner is stopped while model selection remains available."}
        </p>
      </section>

      <section className="metric-grid">
        <MetricCard label="Current CPU request" value={formatCores(latest.current_cpu_req)} helper="cluster workload demand" />
        <MetricCard label="CPU capacity" value={formatCores(latest.current_cpu_cap)} helper="worker nodes only" />
        <MetricCard label="Memory request" value={formatGiB(latest.current_mem_req)} helper="scheduled workload demand" />
        <MetricCard label="Memory capacity" value={formatGiB(latest.current_mem_cap)} helper="worker nodes only" />
        <MetricCard label="Pending pods" value={formatCount(latest.pending_pods)} helper="current scheduling pressure" tone={latest.pending_pods > 0 ? "warn" : "ok"} />
        <MetricCard label="Active model" value={activeModel?.name ?? latest.active_model} helper={activeModel?.status ?? "configured"} />
        <MetricCard label="Recommendation" value={decisionLabel(latest.latest_decision)} helper="guardrail approved" tone={decisionTone(latest.latest_decision)} />
        <MetricCard label="Autoscaler" value={formatStatusLabel(autoscaler?.state ?? "unknown")} helper={isCaMode ? "CA selected" : "AI selected"} tone={autoscaler?.state === "error" ? "warn" : "neutral"} />
        <MetricCard label="Actuator" value={formatActuatorState(autoscaler)} helper={formatRunnerState(autoscaler)} tone={isCaMode || autoscaler?.ai_actuator_state === "active" ? "ok" : "neutral"} />
        <MetricCard label="History buffer" value={`${autoscaler?.history_length ?? 0}/${autoscaler?.required_history ?? 30}`} helper="points for AI input" />
      </section>

      <section className="dashboard-panel manual-panel">
        <div className="panel-heading compact">
          <div>
            <span>Manual scaling</span>
            <h2>{isCaMode ? "CA manual scale" : "AI manual scale"}</h2>
          </div>
          <span className="unit-pill">{isCaMode ? "Uses CA scripts" : "Uses NodeManager"}</span>
        </div>
        <div className="manual-actions">
          <button
            className="scale-out"
            disabled={manualDisabled}
            onClick={() => setConfirmDirection("scale_out")}
            type="button"
          >
            {manualDirection === "scale_out" ? "Scaling out..." : "Force scale out"}
          </button>
          <button
            className="scale-in"
            disabled={manualDisabled}
            onClick={() => setConfirmDirection("scale_in")}
            type="button"
          >
            {manualDirection === "scale_in" ? "Scaling in..." : "Force scale in"}
          </button>
        </div>
        <p className="mode-note">
          {manualDisabledReason
            ? manualDisabledReason
            : "Manual controls obey the selected autoscaler mode and require confirmation before running real cluster commands."}
        </p>
        {manualError ? <p className="model-error">{manualError}</p> : null}
        {manualResult ? (
          <div className={`manual-result ${manualResult.success ? "ok" : "warn"}`}>
            <strong>{manualResult.success ? "Manual action completed" : "Manual action failed"}</strong>
            <span>{manualResult.message}</span>
            <small>{manualResult.target ? `Target: ${manualResult.target}` : "No target selected"}</small>
          </div>
        ) : null}
      </section>

      {confirmDirection ? (
        <ManualScaleConfirmModal
          direction={confirmDirection}
          isBusy={Boolean(manualDirection)}
          mode={mode}
          onCancel={() => setConfirmDirection("")}
          onConfirm={() => handleManualScale(confirmDirection)}
        />
      ) : null}

      <section className="dashboard-panel chart-panel">
        <div className="panel-heading">
          <div>
            <span>Last 2 hours</span>
            <h2>CPU request vs 5-minute prediction</h2>
          </div>
          <div className={`decision-badge ${latest.latest_decision}`}>{decisionLabel(latest.latest_decision)}</div>
        </div>

        <div className="chart-wrap">
          <LineChart className="chart-canvas" width={900} height={360} data={chartData} margin={{ top: 16, right: 22, left: 0, bottom: 4 }}>
            <CartesianGrid stroke="#e3ebe4" vertical={false} />
            <XAxis dataKey="timeLabel" tick={{ fill: "#69776f", fontSize: 12 }} tickLine={false} axisLine={false} minTickGap={28} />
            <YAxis tick={{ fill: "#69776f", fontSize: 12 }} tickFormatter={(value) => `${value}c`} tickLine={false} axisLine={false} width={42} />
            <Tooltip content={<ChartTooltip />} />
            <Legend wrapperStyle={{ fontSize: 13 }} />
            <Line type="monotone" dataKey="cpu_req" name="Current CPU request" stroke="#207858" strokeWidth={3} dot={false} />
            <Line type="monotone" dataKey="prediction" name="AI prediction +5m" stroke="#f0b429" strokeWidth={4} dot={false} strokeDasharray="8 5" connectNulls />
            <Line type="monotone" dataKey="cpu_cap" name="CPU capacity" stroke="#9aa9a0" strokeWidth={2} dot={false} strokeDasharray="2 6" />
          </LineChart>
        </div>
      </section>

      <section className="dashboard-panel chart-panel pattern-chart-panel">
        <div className="panel-heading">
          <div>
            <span>Model comparison graph</span>
            <h2>Pattern prediction grid</h2>
          </div>
          <span className="unit-pill">5-minute CPU request forecast</span>
        </div>

        <div className="pattern-grid">
          {PATTERN_CHARTS.map((pattern) => {
            const model = dashboard.models.find((item) => item.key === pattern.key);
            return (
              <PatternChart
                active={model?.active ?? false}
                color={pattern.color}
                data={chartData}
                dataKey={pattern.dataKey}
                key={pattern.key}
                name={pattern.name}
              />
            );
          })}
        </div>
      </section>

      <section className="dashboard-columns">
        <div className="dashboard-panel">
          <div className="panel-heading compact">
            <div>
              <span>Model comparison</span>
              <h2>Four workload patterns</h2>
            </div>
          </div>
          <div className="model-selector" aria-label="Select active model">
            {dashboard.models.map((model) => (
              <button
                className={model.active ? "active" : ""}
                disabled={isCaMode || model.status !== "ready" || Boolean(switchingModel)}
                key={model.key}
                onClick={() => handleModelSelect(model.key)}
                type="button"
              >
                {switchingModel === model.key ? "Switching..." : model.name}
              </button>
            ))}
          </div>
          {isCaMode ? <p className="model-lock-note">Model selection is locked in CA mode. Predictions continue for monitoring only.</p> : null}
          {modelError ? <p className="model-error">{modelError}</p> : null}
          <div className="model-list">
            {dashboard.models.map((model) => (
              <div className={`model-row ${model.active ? "active" : ""}`} key={model.key}>
                <div>
                  <strong>{model.name}</strong>
                  <span>{model.status}{model.fit_error !== null ? ` · MAE ${model.fit_error}` : ""}</span>
                </div>
                <b>{model.latest_prediction === null ? "No output" : formatCores(model.latest_prediction)}</b>
              </div>
            ))}
          </div>
        </div>

        <div className="dashboard-panel guardrail-panel">
          <div className="panel-heading compact">
            <div>
              <span>Guardrail</span>
              <h2>Recommendation details</h2>
            </div>
          </div>
          <div className={`guardrail-callout ${dashboard.guardrail.decision}`}>
            <span>{dashboard.guardrail.label}</span>
            <strong>{dashboard.guardrail.reason}</strong>
          </div>
          <dl className="guardrail-metrics">
            <div>
              <dt>Raw model output</dt>
              <dd>{dashboard.guardrail.raw_prediction === null ? "Unavailable" : formatCores(dashboard.guardrail.raw_prediction)}</dd>
            </div>
            <div>
              <dt>Engine action</dt>
              <dd>{autoscaler?.latest_action ?? "Unknown"}</dd>
            </div>
            <div>
              <dt>Actuator</dt>
              <dd>{formatActuatorState(autoscaler)}</dd>
            </div>
            <div>
              <dt>CA runner</dt>
              <dd>{formatRunnerState(autoscaler)}</dd>
            </div>
            <div>
              <dt>Usable CPU capacity</dt>
              <dd>{formatCores(dashboard.guardrail.usable_cpu_capacity)}</dd>
            </div>
            <div>
              <dt>Feature order</dt>
              <dd>{dashboard.feature_order.join(", ")}</dd>
            </div>
            <div>
              <dt>Latest AI input</dt>
              <dd>{formatModelInput(dashboard)}</dd>
            </div>
          </dl>
        </div>
      </section>
    </div>
  );
}

function MonitoringDashboard({ token }: { token: string }) {
  const [range, setRange] = useState("2h");
  const [overview, setOverview] = useState<MonitoringOverview | null>(null);
  const [error, setError] = useState("");
  const [refreshError, setRefreshError] = useState("");
  const [isLoading, setIsLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [promql, setPromql] = useState('sum(kube_pod_status_phase{phase="Pending",namespace="default"})');
  const [queryResult, setQueryResult] = useState<MonitoringQueryResponse | null>(null);
  const [queryError, setQueryError] = useState("");
  const [isQuerying, setIsQuerying] = useState(false);
  const isMountedRef = useRef(false);
  const inFlightRef = useRef(false);
  const hasDataRef = useRef(false);

  const refreshMonitoring = useCallback(
    async ({ silent = false, force = false }: { silent?: boolean; force?: boolean } = {}) => {
      if (inFlightRef.current && !force) return;
      inFlightRef.current = true;
      if (!silent) {
        setIsLoading(true);
        setError("");
      }
      try {
        const data = await getMonitoringOverview(token, range, 60);
        if (!isMountedRef.current) return;
        hasDataRef.current = true;
        setOverview(data);
        setLastUpdated(new Date());
        setRefreshError("");
        setError("");
      } catch (err) {
        if (!isMountedRef.current) return;
        const message = err instanceof Error ? err.message : "Unable to load monitoring data";
        if (!silent || !hasDataRef.current) {
          setError(message);
        } else {
          setRefreshError(message);
        }
      } finally {
        inFlightRef.current = false;
        if (isMountedRef.current && !silent) setIsLoading(false);
      }
    },
    [range, token],
  );

  useEffect(() => {
    isMountedRef.current = true;
    hasDataRef.current = false;
    void refreshMonitoring({ force: true });
    const intervalId = window.setInterval(() => {
      void refreshMonitoring({ silent: true });
    }, MONITORING_REFRESH_MS);
    return () => {
      isMountedRef.current = false;
      window.clearInterval(intervalId);
    };
  }, [refreshMonitoring]);

  async function handleRunQuery(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setQueryError("");
    setIsQuerying(true);
    try {
      const result = await runMonitoringQuery(token, promql, range, 60);
      setQueryResult(result);
    } catch (err) {
      setQueryError(err instanceof Error ? err.message : "PromQL query failed");
      setQueryResult(null);
    } finally {
      setIsQuerying(false);
    }
  }

  if (isLoading) {
    return (
      <section className="dashboard-state">
        <div className="loading-mark" />
        <p>Loading monitoring panels from Prometheus</p>
      </section>
    );
  }

  if (error) {
    return (
      <section className="dashboard-state error-state">
        <span>Monitoring data is unavailable</span>
        <h2>{error}</h2>
        <p>Check PROMETHEUS_URL and verify the Prometheus NodePort can be reached from this machine.</p>
      </section>
    );
  }

  return (
    <div className="monitoring-dashboard">
      {refreshError ? (
        <div className="refresh-banner" role="status">
          Monitoring refresh failed. Showing cached panels. {refreshError}
        </div>
      ) : null}

      <section className="dashboard-panel monitoring-toolbar">
        <div>
          <span>Time range</span>
          <h2>Grafana-style cluster panels</h2>
        </div>
        <div className="range-selector" aria-label="Select monitoring time range">
          {MONITORING_RANGES.map((item) => (
            <button className={range === item ? "active" : ""} key={item} onClick={() => setRange(item)} type="button">
              {item}
            </button>
          ))}
        </div>
        <button className="refresh-button" onClick={() => refreshMonitoring({ force: true })} type="button">
          Refresh
        </button>
        <span className="unit-pill">{lastUpdated ? `Live · ${formatRefreshTime(lastUpdated)}` : "Live"}</span>
      </section>

      <section className="monitoring-grid">
        {(overview?.panels ?? []).map((panel) => (
          <MonitoringChart key={panel.key} panel={panel} />
        ))}
      </section>

      <section className="dashboard-panel promql-panel">
        <div className="panel-heading compact">
          <div>
            <span>PromQL explorer</span>
            <h2>Run ad-hoc Prometheus query</h2>
          </div>
          <span className="unit-pill">{range}</span>
        </div>
        <form className="promql-form" onSubmit={handleRunQuery}>
          <textarea
            onChange={(event) => setPromql(event.target.value)}
            rows={3}
            spellCheck={false}
            value={promql}
          />
          <button disabled={isQuerying} type="submit">{isQuerying ? "Running..." : "Run query"}</button>
        </form>
        {queryError ? <p className="model-error">{queryError}</p> : null}
        {queryResult ? (
          queryResult.series.length ? (
            <MonitoringChart
              panel={{
                key: "promql-result",
                title: "PromQL result",
                unit: "value",
                series: queryResult.series,
              }}
            />
          ) : (
            <p className="empty-note">Prometheus returned no time series for this query.</p>
          )
        ) : null}
      </section>

      <ScaleEventsTable events={overview?.recent_scale_events ?? []} />
    </div>
  );
}

function MonitoringChart({ panel }: { panel: MonitoringPanel }) {
  const { data, keys } = useMemo(() => chartRowsFromSeries(panel.series), [panel.series]);
  return (
    <article className="dashboard-panel monitoring-chart-card">
      <div className="panel-heading compact">
        <div>
          <span>{panel.unit}</span>
          <h2>{panel.title}</h2>
        </div>
      </div>
      {data.length ? (
        <div className="monitoring-chart-wrap">
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={data} margin={{ top: 12, right: 18, left: -12, bottom: 0 }}>
              <CartesianGrid stroke="#e3ebe4" vertical={false} />
              <XAxis dataKey="timeLabel" tick={{ fill: "#69776f", fontSize: 11 }} tickLine={false} axisLine={false} minTickGap={30} />
              <YAxis tick={{ fill: "#69776f", fontSize: 11 }} tickFormatter={(value) => formatMonitoringValue(Number(value), panel.unit)} tickLine={false} axisLine={false} width={54} />
              <Tooltip content={<MonitoringTooltip unit={panel.unit} />} />
              <Legend wrapperStyle={{ fontSize: 11 }} />
              {keys.map((key, index) => (
                <Line
                  connectNulls
                  dataKey={key}
                  dot={false}
                  key={key}
                  name={panel.series[index]?.name ?? key}
                  stroke={monitoringColor(index)}
                  strokeWidth={2.5}
                  type="monotone"
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
      ) : (
        <p className="empty-note">No data returned for this panel.</p>
      )}
    </article>
  );
}

function ScaleEventsTable({ events }: { events: MonitoringOverview["recent_scale_events"] }) {
  return (
    <section className="dashboard-panel scale-events-panel">
      <div className="panel-heading compact">
        <div>
          <span>Scale history</span>
          <h2>Recent scale events</h2>
        </div>
      </div>
      {events.length ? (
        <div className="events-table-wrap">
          <table className="events-table">
            <thead>
              <tr>
                <th>Time</th>
                <th>Source</th>
                <th>Mode</th>
                <th>Direction</th>
                <th>Target</th>
                <th>Status</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {events.map((event) => (
                <tr key={event.id}>
                  <td>{formatDateTime(event.timestamp)}</td>
                  <td>{event.source}</td>
                  <td>{event.mode.toUpperCase()}</td>
                  <td>{event.direction.replace("_", " ")}</td>
                  <td>{event.target ?? "-"}</td>
                  <td><span className={`status-pill ${event.success ? "ok" : "warn"}`}>{event.success ? "success" : "failed"}</span></td>
                  <td>{event.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty-note">No scale events have been recorded yet.</p>
      )}
    </section>
  );
}

function AlertsDashboard({ token }: { token: string }) {
  const [overview, setOverview] = useState<AlertsOverview | null>(null);
  const [error, setError] = useState("");
  const [isLoading, setIsLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [editingRule, setEditingRule] = useState<AlertRule | null>(null);
  const [form, setForm] = useState<AlertRulePayload>(defaultAlertForm());
  const [testEmail, setTestEmail] = useState("");
  const [testResult, setTestResult] = useState("");
  const [testError, setTestError] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<AlertRule | null>(null);

  const loadAlerts = useCallback(async () => {
    setError("");
    try {
      const data = await getAlertsOverview(token);
      setOverview(data);
      if (!testEmail && data.rules[0]?.recipient_email) setTestEmail(data.rules[0].recipient_email);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to load alerts");
    } finally {
      setIsLoading(false);
    }
  }, [testEmail, token]);

  useEffect(() => {
    void loadAlerts();
    const intervalId = window.setInterval(() => void loadAlerts(), 30_000);
    return () => window.clearInterval(intervalId);
  }, [loadAlerts]);

  const selectedCondition = ALERT_CONDITIONS.find((item) => item.key === form.condition) ?? ALERT_CONDITIONS[0];

  function startEdit(rule: AlertRule) {
    setEditingRule(rule);
    setForm({
      name: rule.name,
      condition: rule.condition,
      threshold: rule.threshold,
      custom_query: rule.custom_query,
      duration_minutes: rule.duration_minutes,
      cooldown_minutes: rule.cooldown_minutes,
      recipient_email: rule.recipient_email,
      enabled: rule.enabled,
    });
  }

  function resetForm() {
    setEditingRule(null);
    setForm(defaultAlertForm());
  }

  async function handleSaveRule(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError("");
    const payload = {
      ...form,
      threshold: selectedCondition.needsThreshold ? Number(form.threshold ?? 0) : null,
      custom_query: form.condition === "custom_promql_gt" ? form.custom_query?.trim() || null : null,
    };
    try {
      if (editingRule) {
        await updateAlertRule(token, editingRule.id, payload);
      } else {
        await createAlertRule(token, payload);
      }
      resetForm();
      await loadAlerts();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to save alert rule");
    } finally {
      setSaving(false);
    }
  }

  async function handleToggleRule(rule: AlertRule) {
    await updateAlertRule(token, rule.id, {
      name: rule.name,
      condition: rule.condition,
      threshold: rule.threshold,
      custom_query: rule.custom_query,
      duration_minutes: rule.duration_minutes,
      cooldown_minutes: rule.cooldown_minutes,
      recipient_email: rule.recipient_email,
      enabled: !rule.enabled,
    });
    await loadAlerts();
  }

  async function handleDeleteRule() {
    if (!deleteTarget) return;
    await deleteAlertRule(token, deleteTarget.id);
    setDeleteTarget(null);
    await loadAlerts();
  }

  async function handleTestEmail(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTestError("");
    setTestResult("");
    try {
      const result = await testAlertEmail(token, testEmail);
      setTestResult(result.message);
    } catch (err) {
      setTestError(err instanceof Error ? err.message : "Unable to send test email");
    }
  }

  if (isLoading) {
    return (
      <section className="dashboard-state">
        <div className="loading-mark" />
        <p>Loading alert rules</p>
      </section>
    );
  }

  return (
    <div className="alerts-dashboard">
      {error ? <div className="refresh-banner">{error}</div> : null}
      <section className="metric-grid">
        <MetricCard label="Enabled rules" value={`${overview?.enabled_rules ?? 0}`} helper="active alert policies" />
        <MetricCard label="Firing alerts" value={`${overview?.firing_alerts ?? 0}`} helper="currently firing" tone={(overview?.firing_alerts ?? 0) > 0 ? "warn" : "ok"} />
        <MetricCard label="SMTP" value={overview?.smtp_configured ? "Configured" : "Missing"} helper="email delivery" tone={overview?.smtp_configured ? "ok" : "warn"} />
        <MetricCard label="Last sent" value={overview?.last_sent_at ? formatTime(overview.last_sent_at) : "None"} helper="latest email event" />
      </section>

      <section className="dashboard-panel alert-form-panel">
        <div className="panel-heading compact">
          <div>
            <span>Alert rule</span>
            <h2>{editingRule ? "Edit rule" : "Create rule"}</h2>
          </div>
          {editingRule ? <button className="refresh-button" onClick={resetForm} type="button">New rule</button> : null}
        </div>
        <form className="alert-form" onSubmit={handleSaveRule}>
          <label>
            Rule name
            <input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} required />
          </label>
          <label>
            Condition
            <select
              value={form.condition}
              onChange={(event) => {
                const condition = event.target.value as AlertCondition;
                const meta = ALERT_CONDITIONS.find((item) => item.key === condition);
                setForm({
                  ...form,
                  condition,
                  threshold: meta?.needsThreshold ? form.threshold ?? 1 : null,
                  custom_query: condition === "custom_promql_gt" ? form.custom_query : null,
                });
              }}
            >
              {ALERT_CONDITIONS.map((condition) => (
                <option key={condition.key} value={condition.key}>{condition.label}</option>
              ))}
            </select>
          </label>
          <label>
            Threshold {selectedCondition.needsThreshold ? `(${selectedCondition.unit})` : ""}
            <input
              disabled={!selectedCondition.needsThreshold}
              min="0"
              onChange={(event) => setForm({ ...form, threshold: Number(event.target.value) })}
              step="0.1"
              type="number"
              value={form.threshold ?? ""}
            />
          </label>
          {form.condition === "custom_promql_gt" ? (
            <label className="alert-query-field">
              PromQL instant query
              <textarea
                onChange={(event) => setForm({ ...form, custom_query: event.target.value })}
                placeholder='sum(kube_pod_status_phase{phase="Pending"})'
                rows={3}
                spellCheck={false}
                value={form.custom_query ?? ""}
              />
            </label>
          ) : null}
          <label>
            Duration (minutes)
            <input min="0" onChange={(event) => setForm({ ...form, duration_minutes: Number(event.target.value) })} type="number" value={form.duration_minutes} />
          </label>
          <label>
            Cooldown (minutes)
            <input min="1" onChange={(event) => setForm({ ...form, cooldown_minutes: Number(event.target.value) })} type="number" value={form.cooldown_minutes} />
          </label>
          <label>
            Recipient email
            <input type="email" value={form.recipient_email} onChange={(event) => setForm({ ...form, recipient_email: event.target.value })} required />
          </label>
          <label className="checkbox-label">
            <input checked={form.enabled} onChange={(event) => setForm({ ...form, enabled: event.target.checked })} type="checkbox" />
            Enabled
          </label>
          <button disabled={saving} type="submit">{saving ? "Saving..." : editingRule ? "Save rule" : "Create rule"}</button>
        </form>
      </section>

      <section className="dashboard-panel promql-panel">
        <div className="panel-heading compact">
          <div>
            <span>Email route</span>
            <h2>Test SMTP delivery</h2>
          </div>
        </div>
        <form className="promql-form" onSubmit={handleTestEmail}>
          <input type="email" value={testEmail} onChange={(event) => setTestEmail(event.target.value)} placeholder="admin@example.com" required />
          <button type="submit">Send test</button>
        </form>
        {testResult ? <p className="manual-result ok">{testResult}</p> : null}
        {testError ? <p className="model-error">{testError}</p> : null}
      </section>

      <AlertRulesTable rules={overview?.rules ?? []} onDelete={setDeleteTarget} onEdit={startEdit} onToggle={handleToggleRule} />
      <AlertEventsTable events={overview?.events ?? []} />
      {deleteTarget ? (
        <AlertDeleteConfirmModal
          rule={deleteTarget}
          onCancel={() => setDeleteTarget(null)}
          onConfirm={handleDeleteRule}
        />
      ) : null}
    </div>
  );
}

function AlertRulesTable({
  rules,
  onDelete,
  onEdit,
  onToggle,
}: {
  rules: AlertRule[];
  onDelete: (rule: AlertRule) => void;
  onEdit: (rule: AlertRule) => void;
  onToggle: (rule: AlertRule) => void;
}) {
  return (
    <section className="dashboard-panel scale-events-panel">
      <div className="panel-heading compact">
        <div>
          <span>Rules</span>
          <h2>Alert policies</h2>
        </div>
      </div>
      {rules.length ? (
        <div className="events-table-wrap">
          <table className="events-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Condition</th>
                <th>Threshold</th>
                <th>Duration</th>
                <th>Cooldown</th>
                <th>Recipient</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {rules.map((rule) => (
                <tr key={rule.id}>
                  <td>
                    <strong>{rule.name}</strong>
                    {rule.custom_query ? <small className="query-preview">{rule.custom_query}</small> : null}
                  </td>
                  <td>
                    {alertConditionLabel(rule.condition)}
                    {rule.custom_query ? <small className="query-preview">instant query</small> : null}
                  </td>
                  <td>{rule.threshold ?? "-"}</td>
                  <td>{rule.duration_minutes}m</td>
                  <td>{rule.cooldown_minutes}m</td>
                  <td>{rule.recipient_email}</td>
                  <td><span className={`status-pill ${rule.last_status === "firing" ? "warn" : "ok"}`}>{formatStatusLabel(rule.enabled ? rule.last_status : "disabled")}</span></td>
                  <td>
                    <div className="table-actions">
                      <button onClick={() => onEdit(rule)} type="button">Edit</button>
                      <button onClick={() => onToggle(rule)} type="button">{rule.enabled ? "Disable" : "Enable"}</button>
                      <button onClick={() => onDelete(rule)} type="button">Delete</button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty-note">No alert rules yet.</p>
      )}
    </section>
  );
}

function AlertEventsTable({ events }: { events: AlertsOverview["events"] }) {
  return (
    <section className="dashboard-panel scale-events-panel">
      <div className="panel-heading compact">
        <div>
          <span>History</span>
          <h2>Alert events</h2>
        </div>
      </div>
      {events.length ? (
        <div className="events-table-wrap">
          <table className="events-table">
            <thead>
              <tr>
                <th>Time</th>
                <th>Rule</th>
                <th>Status</th>
                <th>Value</th>
                <th>Threshold</th>
                <th>Recipient</th>
                <th>Message</th>
              </tr>
            </thead>
            <tbody>
              {events.map((event) => (
                <tr key={event.id}>
                  <td>{formatDateTime(event.created_at)}</td>
                  <td>{event.rule_name}</td>
                  <td><span className={`status-pill ${event.status === "sent" || event.status === "resolved" ? "ok" : "warn"}`}>{formatStatusLabel(event.status)}</span></td>
                  <td>{event.value === null ? "-" : Number(event.value.toFixed(2))}</td>
                  <td>{event.threshold ?? "-"}</td>
                  <td>{event.recipient_email}</td>
                  <td>{event.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty-note">No alert events yet.</p>
      )}
    </section>
  );
}

function AlertDeleteConfirmModal({
  rule,
  onCancel,
  onConfirm,
}: {
  rule: AlertRule;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onCancel();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onCancel]);

  return (
    <div className="modal-layer" role="presentation">
      <button className="modal-backdrop" onClick={onCancel} type="button" aria-label="Cancel delete alert rule" />
      <section className="scale-modal" role="dialog" aria-modal="true" aria-labelledby="alert-delete-title">
        <div className="scale-modal-icon delete">!</div>
        <div>
          <span className="scale-modal-kicker">Delete alert rule</span>
          <h2 id="alert-delete-title">{rule.name}</h2>
          <p>This will stop evaluating this rule and remove it from the active alert policy list.</p>
        </div>
        <dl className="scale-modal-details">
          <div>
            <dt>Condition</dt>
            <dd>{alertConditionLabel(rule.condition)}</dd>
          </div>
          <div>
            <dt>Recipient</dt>
            <dd>{rule.recipient_email}</dd>
          </div>
          <div>
            <dt>Status</dt>
            <dd>{formatStatusLabel(rule.enabled ? rule.last_status : "disabled")}</dd>
          </div>
        </dl>
        {rule.custom_query ? <div className="scale-modal-warning">{rule.custom_query}</div> : null}
        <div className="scale-modal-actions">
          <button className="secondary" onClick={onCancel} type="button">Cancel</button>
          <button className="danger" onClick={onConfirm} type="button">Delete rule</button>
        </div>
      </section>
    </div>
  );
}

function ManualScaleConfirmModal({
  direction,
  isBusy,
  mode,
  onCancel,
  onConfirm,
}: {
  direction: ManualScaleDirection;
  isBusy: boolean;
  mode: AutoscalerMode;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const isScaleOut = direction === "scale_out";
  const actionLabel = isScaleOut ? "Force scale out" : "Force scale in";
  const modeLabel = mode === "ca" ? "CA local loop" : "AI predictive model";

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !isBusy) {
        onCancel();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isBusy, onCancel]);

  return (
    <div className="modal-layer" role="presentation">
      <button className="modal-backdrop" disabled={isBusy} onClick={onCancel} type="button" aria-label="Cancel manual scale action" />
      <section className="scale-modal" role="dialog" aria-modal="true" aria-labelledby="scale-modal-title">
        <div className={`scale-modal-icon ${isScaleOut ? "scale-out" : "scale-in"}`}>
          {isScaleOut ? "+" : "-"}
        </div>
        <div>
          <span className="scale-modal-kicker">Real cluster command</span>
          <h2 id="scale-modal-title">{actionLabel}</h2>
          <p>
            This will run through <strong>{modeLabel}</strong> and target only the elastic worker
            <strong> {SCALE_TARGET_WORKER_IP}</strong>.
          </p>
        </div>
        <dl className="scale-modal-details">
          <div>
            <dt>Mode</dt>
            <dd>{mode === "ca" ? "CA" : "AI"}</dd>
          </div>
          <div>
            <dt>Target</dt>
            <dd>{SCALE_TARGET_WORKER_IP}</dd>
          </div>
          <div>
            <dt>Direction</dt>
            <dd>{isScaleOut ? "Join elastic worker" : "Kick elastic worker"}</dd>
          </div>
        </dl>
        <div className="scale-modal-warning">
          Confirm only when the Kubernetes master and worker SSH path are ready.
        </div>
        <div className="scale-modal-actions">
          <button className="secondary" disabled={isBusy} onClick={onCancel} type="button">Cancel</button>
          <button className={isScaleOut ? "scale-out" : "scale-in"} disabled={isBusy} onClick={onConfirm} type="button">
            {isBusy ? "Running..." : `Run ${isScaleOut ? "scale out" : "scale in"}`}
          </button>
        </div>
      </section>
    </div>
  );
}

function PatternChart({
  active,
  color,
  data,
  dataKey,
  name,
}: {
  active: boolean;
  color: string;
  data: Array<DashboardOverview["series"][number] & { timeLabel: string }>;
  dataKey: string;
  name: string;
}) {
  return (
    <div className={`pattern-card ${active ? "active" : ""}`}>
      <div className="pattern-card-header">
        <div>
          <span>Workload pattern</span>
          <strong>{name}</strong>
        </div>
        {active ? <b>Active</b> : null}
      </div>
      <div className="pattern-chart-wrap">
        <LineChart width={360} height={230} data={data} margin={{ top: 10, right: 12, left: -10, bottom: 0 }}>
          <CartesianGrid stroke="#e3ebe4" vertical={false} />
          <XAxis dataKey="timeLabel" tick={{ fill: "#69776f", fontSize: 11 }} tickLine={false} axisLine={false} minTickGap={32} />
          <YAxis tick={{ fill: "#69776f", fontSize: 11 }} tickFormatter={(value) => `${value}c`} tickLine={false} axisLine={false} width={38} />
          <Tooltip content={<ChartTooltip />} />
          <Legend wrapperStyle={{ fontSize: 11 }} />
          <Line type="monotone" dataKey="cpu_req" name="Current CPU request" stroke="#173f35" strokeWidth={2.4} dot={false} />
          <Line type="monotone" dataKey={dataKey} name={`${name} prediction`} stroke={color} strokeWidth={active ? 3.4 : 2.6} dot={false} strokeDasharray="8 5" connectNulls />
          <Line type="monotone" dataKey="cpu_cap" name="CPU capacity" stroke="#9aa9a0" strokeWidth={1.8} dot={false} strokeDasharray="2 6" />
        </LineChart>
      </div>
    </div>
  );
}

function MetricCard({ label, value, helper, tone = "neutral" }: { label: string; value: string; helper: string; tone?: "neutral" | "ok" | "warn" | "scale_up" | "scale_down" | "hold" }) {
  return (
    <div className={`metric-card ${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
      <small>{helper}</small>
    </div>
  );
}

function ChartTooltip({ active, payload, label }: { active?: boolean; payload?: Array<{ name: string; value: number | null; color: string }>; label?: string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="chart-tooltip">
      <strong>{label}</strong>
      {payload.map((entry) => (
        <span key={entry.name} style={{ color: entry.color }}>
          {entry.name}: {entry.value === null ? "n/a" : formatCores(entry.value)}
        </span>
      ))}
    </div>
  );
}

function MonitoringTooltip({
  active,
  payload,
  label,
  unit,
}: {
  active?: boolean;
  payload?: Array<{ name: string; value: number | null; color: string }>;
  label?: string;
  unit: string;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="chart-tooltip">
      <strong>{label}</strong>
      {payload.map((entry) => (
        <span key={entry.name} style={{ color: entry.color }}>
          {entry.name}: {entry.value === null ? "n/a" : formatMonitoringValue(entry.value, unit)}
        </span>
      ))}
    </div>
  );
}

function chartRowsFromSeries(series: MonitoringSeries[]) {
  const rows = new Map<string, Record<string, number | string | null>>();
  const keys = series.map((_, index) => `series_${index}`);
  series.forEach((item, index) => {
    const key = keys[index];
    item.points.forEach((point) => {
      const row = rows.get(point.timestamp) ?? {
        timestamp: point.timestamp,
        timeLabel: formatTime(point.timestamp),
      };
      row[key] = point.value;
      rows.set(point.timestamp, row);
    });
  });
  return {
    keys,
    data: Array.from(rows.values()).sort((a, b) => String(a.timestamp).localeCompare(String(b.timestamp))),
  };
}

function monitoringColor(index: number) {
  return ["#207858", "#2c6fbb", "#f0b429", "#c14343", "#7c4dff", "#63756b"][index % 6];
}

function defaultAlertForm(): AlertRulePayload {
  return {
    name: "Pending pods alert",
    condition: "pending_pods_gt",
    threshold: 0,
    custom_query: null,
    duration_minutes: 1,
    cooldown_minutes: 15,
    recipient_email: "",
    enabled: true,
  };
}

function alertConditionLabel(condition: string) {
  return ALERT_CONDITIONS.find((item) => item.key === condition)?.label ?? condition;
}

function formatStatusLabel(value: string) {
  return value
    .split("_")
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function decisionLabel(decision: Decision) {
  return {
    scale_up: "Scale up",
    scale_down: "Scale down",
    hold: "Hold",
  }[decision];
}

function decisionTone(decision: Decision) {
  return decision;
}

function formatActuatorState(autoscaler: DashboardOverview["autoscaler"]) {
  if (!autoscaler) {
    return "Unknown";
  }
  if (autoscaler.mode === "ca") {
    return autoscaler.ca_runner_state === "running" ? "CA actuator active" : "CA selected";
  }
  if (!autoscaler.actuator_available) {
    return "NodeManager unavailable";
  }
  return autoscaler.ai_actuator_state === "active" ? "AI actuator active" : "AI monitor-only";
}

function formatRunnerState(autoscaler: DashboardOverview["autoscaler"]) {
  if (!autoscaler) {
    return "status unavailable";
  }
  if (autoscaler.mode === "ai") {
    return "CA stopped";
  }
  if (!autoscaler.ca_runner_enabled) {
    return "CA runner disabled";
  }
  if (autoscaler.ca_runner_pid) {
    return `pid ${autoscaler.ca_runner_pid}`;
  }
  return autoscaler.ca_runner_error ?? autoscaler.ca_runner_state;
}

function manualScaleDisabledReason(autoscaler: DashboardOverview["autoscaler"]) {
  if (!autoscaler) {
    return "Autoscaler status is unavailable.";
  }
  if (autoscaler.mode === "ai") {
    if (!autoscaler.autoscale_enabled) {
      return "AI autoscaler is disabled.";
    }
    if (!autoscaler.actuator_enabled) {
      return "AI actuator is disabled by AUTOSCALER_ACTUATOR_ENABLED=false.";
    }
    if (!autoscaler.actuator_available) {
      return "NodeManager is unavailable.";
    }
    return "";
  }
  if (!autoscaler.ca_runner_enabled) {
    return "CA runner is disabled by CA_RUNNER_ENABLED=false.";
  }
  return "";
}

function formatCores(value: number) {
  return `${Number(value.toFixed(value >= 10 ? 1 : 2))} cores`;
}

function formatGiB(value: number) {
  if (value >= 1024) return `${Number((value / 1024).toFixed(2))} TiB`;
  return `${Number(value.toFixed(value >= 10 ? 1 : 2))} GiB`;
}

function formatCount(value: number) {
  return `${Math.round(value)}`;
}

function formatMonitoringValue(value: number, unit: string) {
  if (unit === "cores") return `${Number(value.toFixed(value >= 10 ? 1 : 2))}c`;
  if (unit === "GiB") return `${Number(value.toFixed(value >= 10 ? 1 : 2))} GiB`;
  if (unit === "%") return `${Number(value.toFixed(1))}%`;
  if (unit === "pods" || unit === "nodes") return `${Math.round(value)}`;
  return `${Number(value.toFixed(Math.abs(value) >= 10 ? 1 : 2))}`;
}

function formatTime(value: string) {
  return new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" }).format(new Date(value));
}

function formatDateTime(value: string) {
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(new Date(value));
}

function formatRefreshTime(value: Date) {
  return new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(value);
}

function formatModelInput(dashboard: DashboardOverview) {
  const values = dashboard.model_input_debug.latest_features;
  return `CPU ${formatCores(values.cpu_req)} / ${formatCores(values.cpu_cap)}, Mem ${formatGiB(values.mem_req)} / ${formatGiB(values.mem_cap)}`;
}

export default App;
