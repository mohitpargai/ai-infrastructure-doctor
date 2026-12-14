export interface User {
  id: string;
  email: string;
  full_name: string;
  is_active: boolean;
  created_at: string;
}

export interface Membership {
  org_id: string;
  org_name: string;
  org_slug: string;
  role: "owner" | "admin" | "member" | "viewer" | string;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: User;
  memberships: Membership[];
}

export interface Project {
  id: string;
  org_id: string;
  name: string;
  slug: string;
  description: string | null;
  created_at: string;
  target_count: number;
}

export interface Target {
  id: string;
  org_id: string;
  project_id: string;
  name: string;
  url: string;
  host: string;
  authorized: boolean;
  authorized_at: string | null;
  enabled: boolean;
  created_at: string;
  last_score: number | null;
  last_run_at: string | null;
  last_run_status: string | null;
  monitor_status: string | null;
}

export interface Monitor {
  id: string;
  org_id: string;
  project_id: string;
  target_id: string;
  name: string;
  interval_seconds: number;
  timeout_seconds: number;
  expected_status_codes: number[];
  latency_threshold_ms: number;
  enabled: boolean;
  status: string;
  consecutive_failures: number;
  last_checked_at: string | null;
  next_check_at: string;
  last_status_code: number | null;
  last_latency_ms: number | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface MonitorCheck {
  id: string;
  monitor_id: string;
  status: string;
  status_code: number | null;
  latency_ms: number | null;
  error: string | null;
  detail: Record<string, unknown>;
  checked_at: string;
}

export interface Incident {
  id: string;
  monitor_id: string;
  status: string;
  severity: string;
  reason: string;
  opened_at: string;
  resolved_at: string | null;
}

export interface Agent {
  id: string;
  org_id: string;
  project_id: string;
  name: string;
  token_prefix: string;
  hostname: string | null;
  platform: string | null;
  agent_version: string | null;
  report_interval_seconds: number;
  last_seen_at: string | null;
  revoked_at: string | null;
  status: string;
  last_seen_age_seconds: number | null;
  created_at: string;
  updated_at: string;
}

export interface ProvisionedAgent extends Agent {
  token: string;
}

export interface ServerSample {
  id: string;
  org_id: string;
  agent_id: string;
  hostname: string;
  cpu_percent: number;
  memory_percent: number;
  disk_percent: number;
  load_1: number | null;
  load_5: number | null;
  load_15: number | null;
  uptime_seconds: number | null;
  process_count: number | null;
  meta: Record<string, unknown>;
  collected_at: string;
  created_at: string;
}

export interface DiagnosticRun {
  id: string;
  org_id: string;
  target_id: string;
  status: string;
  trigger: string;
  triggered_by: string | null;
  score: number | null;
  grade: string | null;
  summary: string | null;
  root_causes: Record<string, unknown>[];
  ai_status: string;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  error: string | null;
  created_at: string;
}

export interface DiagnosticCheck {
  check_key: string;
  title: string;
  category: string;
  status: string;
  score: number;
  weight: number;
  summary: string | null;
  details: Record<string, unknown>;
  duration_ms: number;
}

export interface DiagnosticFinding {
  id: string;
  check_key: string | null;
  severity: string;
  category: string;
  title: string;
  description: string;
  evidence: Record<string, unknown>;
  recommendation: string | null;
}

export interface AiAnalysis {
  id: string;
  run_id: string;
  provider_name: string | null;
  model: string | null;
  status: string;
  risk_level: string | null;
  summary: string | null;
  root_causes: Record<string, unknown>[];
  recommendations: Record<string, unknown>[];
  input_tokens: number | null;
  output_tokens: number | null;
  latency_ms: number | null;
  error: string | null;
  created_at: string;
}

export interface DiagnosticRunDetail extends DiagnosticRun {
  checks: DiagnosticCheck[];
  findings: DiagnosticFinding[];
  ai_analysis: AiAnalysis | null;
}

export interface Recommendation {
  id: string;
  org_id: string;
  run_id: string | null;
  title: string;
  detail: string;
  priority: string;
  category: string;
  source: string;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface Provider {
  id: string;
  org_id: string;
  name: string;
  kind: string;
  base_url: string;
  api_key_last4: string;
  default_model: string;
  is_default: boolean;
  enabled: boolean;
  last_checked_at: string | null;
  last_check_status: string;
  last_check_latency_ms: number | null;
  last_check_error: string | null;
  created_at: string;
}

export interface ProviderHealth {
  status: string;
  latency_ms: number;
  error: string | null;
  checked_at: string;
}

export interface LlmAnalyticsGroup {
  provider_name: string;
  model: string;
  requests: number;
  errors: number;
  error_rate: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  total_tokens: number;
  cost_usd: number;
}

export interface LlmAnalyticsBucket {
  bucket: string;
  requests: number;
  errors: number;
  total_tokens: number;
  cost_usd: number;
}

export interface LlmAnalytics {
  since: string;
  window_hours: number;
  requests: number;
  errors: number;
  error_rate: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  total_tokens: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  groups: LlmAnalyticsGroup[];
  buckets: LlmAnalyticsBucket[];
}

export interface LlmRequest {
  id: string;
  org_id: string;
  provider_id: string | null;
  provider_name: string;
  model: string;
  request_id: string;
  status: string;
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_usd: string | null;
  error_code: string | null;
  error_message: string | null;
  endpoint: string;
  source: string;
  meta: Record<string, unknown>;
  created_at: string;
}

export interface ApiErrorPayload {
  error?: {
    code?: string;
    message?: string;
    details?: unknown;
  };
}
