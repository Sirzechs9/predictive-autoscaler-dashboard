export type User = {
  id: number;
  email: string;
  name: string;
  role: "system_admin" | string;
};

export type LoginResponse = {
  access_token: string;
  token_type: "bearer";
  user: User;
};

export type Decision = "scale_up" | "scale_down" | "hold";

export type DashboardPoint = {
  timestamp: string;
  cpu_req: number;
  cpu_cap: number;
  mem_req: number;
  mem_cap: number;
  pending_pods: number;
  prediction: number | null;
  pattern1_prediction: number | null;
  pattern2_prediction: number | null;
  pattern3_prediction: number | null;
  pattern4_prediction: number | null;
  decision: Decision;
};

export type ModelStatus = {
  key: string;
  name: string;
  status: "ready" | "unavailable" | "error";
  active: boolean;
  latest_prediction: number | null;
  fit_error: number | null;
  reason: string | null;
};

export type ActiveModelResponse = {
  active_model: string;
  models: Array<{
    key: string;
    name: string;
    ready: boolean;
    active: boolean;
    reason: string | null;
  }>;
};

export type AutoscalerMode = "ai" | "ca";
export type ManualScaleDirection = "scale_out" | "scale_in";

export type AutoscalerModeResponse = {
  mode: AutoscalerMode;
  ai_actuator_state: string;
  ca_runner_state: string;
  ca_runner_enabled: boolean;
  ca_runner_pid: number | null;
  ca_runner_error: string | null;
};

export type ManualScaleResponse = {
  direction: ManualScaleDirection;
  mode: AutoscalerMode;
  target: string | null;
  started_at: string;
  finished_at: string;
  success: boolean;
  message: string;
};

export type DashboardOverview = {
  window: string;
  generated_at: string;
  feature_order: string[];
  summary: {
    current_cpu_req: number;
    current_cpu_cap: number;
    current_mem_req: number;
    current_mem_cap: number;
    pending_pods: number;
    active_model: string;
    latest_decision: Decision;
  };
  guardrail: {
    decision: Decision;
    label: string;
    reason: string;
    raw_prediction: number | null;
    usable_cpu_capacity: number;
  };
  series: DashboardPoint[];
  models: ModelStatus[];
  timeline: Array<{
    timestamp: string;
    decision: Decision;
    label: string;
  }>;
  model_input_debug: {
    units: Record<string, string>;
    latest_features: Record<string, number>;
    active_model_scaler_min: number[] | null;
    active_model_scaler_max: number[] | null;
  };
  autoscaler: {
    state: string;
    mode: AutoscalerMode;
    autoscale_enabled: boolean;
    actuator_enabled: boolean;
    actuator_available: boolean;
    ai_actuator_state: string;
    ca_runner_state: string;
    ca_runner_enabled: boolean;
    ca_runner_pid: number | null;
    ca_runner_error: string | null;
    active_model: string;
    history_length: number;
    required_history: number;
    latest_prediction: number | null;
    latest_action: string;
    latest_decision: Decision;
    latest_reason: string;
    latest_error: string | null;
    latest_run_at: string | null;
    latest_action_at: string | null;
    current_workers: number;
    pending_pods: number;
    current_cpu_req: number;
    current_cpu_usage: number;
    running_pods: number;
    manual_action_running: boolean;
    latest_manual_action: ManualScaleResponse | null;
  } | null;
};

export type MonitoringPoint = {
  timestamp: string;
  value: number | null;
};

export type MonitoringSeries = {
  name: string;
  query: string;
  points: MonitoringPoint[];
};

export type MonitoringPanel = {
  key: string;
  title: string;
  unit: string;
  series: MonitoringSeries[];
};

export type ScaleEvent = {
  id: number;
  timestamp: string;
  source: string;
  mode: AutoscalerMode;
  direction: ManualScaleDirection;
  target: string | null;
  success: boolean;
  reason: string;
};

export type MonitoringOverview = {
  window: string;
  step: number;
  generated_at: string;
  panels: MonitoringPanel[];
  recent_scale_events: ScaleEvent[];
};

export type MonitoringQueryResponse = {
  query: string;
  window: string;
  step: number;
  generated_at: string;
  series: MonitoringSeries[];
};

export type AlertCondition =
  | "pending_pods_gt"
  | "cpu_request_utilization_gt"
  | "memory_request_utilization_gt"
  | "cpu_usage_gt"
  | "ai_recommendation_scale_up"
  | "custom_promql_gt";

export type AlertRulePayload = {
  name: string;
  condition: AlertCondition;
  threshold: number | null;
  custom_query: string | null;
  duration_minutes: number;
  cooldown_minutes: number;
  recipient_email: string;
  enabled: boolean;
};

export type AlertRule = AlertRulePayload & {
  id: number;
  firing_since: string | null;
  last_fired_at: string | null;
  last_status: string;
  last_message: string | null;
  created_at: string;
  updated_at: string;
};

export type AlertEvent = {
  id: number;
  rule_id: number | null;
  rule_name: string;
  condition: string;
  status: string;
  value: number | null;
  threshold: number | null;
  recipient_email: string;
  message: string;
  created_at: string;
};

export type AlertsOverview = {
  rules: AlertRule[];
  events: AlertEvent[];
  smtp_configured: boolean;
  enabled_rules: number;
  firing_alerts: number;
  last_sent_at: string | null;
};

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...options.headers,
    },
  });

  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? "Request failed");
  }

  return response.json() as Promise<T>;
}

export function login(email: string, password: string): Promise<LoginResponse> {
  return request<LoginResponse>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function getMe(token: string): Promise<User> {
  return request<User>("/api/auth/me", {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  });
}

export function getDashboardOverview(token: string, window = "120m"): Promise<DashboardOverview> {
  return request<DashboardOverview>(`/api/dashboard/overview?window=${encodeURIComponent(window)}`, {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  });
}

export function getActiveModel(token: string): Promise<ActiveModelResponse> {
  return request<ActiveModelResponse>("/api/models/active", {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  });
}

export function setActiveModel(token: string, model: string): Promise<ActiveModelResponse> {
  return request<ActiveModelResponse>("/api/models/active", {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ model }),
  });
}

export function getAutoscalerMode(token: string): Promise<AutoscalerModeResponse> {
  return request<AutoscalerModeResponse>("/api/autoscaler/mode", {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  });
}

export function setAutoscalerMode(token: string, mode: AutoscalerMode): Promise<AutoscalerModeResponse> {
  return request<AutoscalerModeResponse>("/api/autoscaler/mode", {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ mode }),
  });
}

export function manualScale(token: string, direction: ManualScaleDirection): Promise<ManualScaleResponse> {
  return request<ManualScaleResponse>("/api/autoscaler/manual-scale", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ direction }),
  });
}

export function getMonitoringOverview(token: string, window = "120m", step = 60): Promise<MonitoringOverview> {
  const params = new URLSearchParams({ window, step: String(step) });
  return request<MonitoringOverview>(`/api/monitoring/overview?${params.toString()}`, {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  });
}

export function runMonitoringQuery(
  token: string,
  query: string,
  window = "120m",
  step = 60,
): Promise<MonitoringQueryResponse> {
  return request<MonitoringQueryResponse>("/api/monitoring/query", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ query, window, step }),
  });
}

export function getAlertsOverview(token: string): Promise<AlertsOverview> {
  return request<AlertsOverview>("/api/alerts/overview", {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  });
}

export function createAlertRule(token: string, payload: AlertRulePayload): Promise<AlertRule> {
  return request<AlertRule>("/api/alerts/rules", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  });
}

export function updateAlertRule(token: string, id: number, payload: AlertRulePayload): Promise<AlertRule> {
  return request<AlertRule>(`/api/alerts/rules/${id}`, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  });
}

export function deleteAlertRule(token: string, id: number): Promise<{ deleted: boolean }> {
  return request<{ deleted: boolean }>(`/api/alerts/rules/${id}`, {
    method: "DELETE",
    headers: {
      Authorization: `Bearer ${token}`,
    },
  });
}

export function testAlertEmail(token: string, recipient_email: string): Promise<{ success: boolean; message: string }> {
  return request<{ success: boolean; message: string }>("/api/alerts/test-email", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ recipient_email }),
  });
}
