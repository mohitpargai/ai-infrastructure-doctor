import { useEffect, useMemo, useState, type FormEvent } from "react";

import { api, errorMessage } from "../api/client";
import type {
  LlmAnalytics,
  LlmRequest,
  Provider,
  ProviderHealth,
} from "../api/types";
import { useAuth } from "../auth/AuthProvider";
import {
  AlertIcon,
  CheckIcon,
  LlmIcon,
  PlusIcon,
  RefreshIcon,
} from "../components/Icons";
import {
  Badge,
  EmptyState,
  ErrorNotice,
  Field,
  Loading,
  Modal,
  Notice,
  PageHeader,
  Sparkline,
  StatCard,
  StatusBadge,
} from "../components/ui";
import { useQuery } from "../hooks/useQuery";
import {
  formatCurrency,
  formatDay,
  formatNumber,
  formatPercent,
  timeAgo,
} from "../utils/format";

const emptyForm = {
  name: "",
  base_url: "",
  api_key: "",
  default_model: "",
  is_default: false,
  enabled: true,
};

export default function LlmPage() {
  const { orgId, canAdmin } = useAuth();
  const [windowHours, setWindowHours] = useState(24);
  const [requestStatus, setRequestStatus] = useState("all");
  const providersQuery = useQuery<Provider[]>(
    orgId ? `/orgs/${orgId}/llm/providers` : null
  );
  const analyticsQuery = useQuery<LlmAnalytics>(
    orgId ? `/orgs/${orgId}/llm/analytics?window_hours=${windowHours}` : null,
    { pollMs: 30000 }
  );
  const requestsPath = orgId
    ? `/orgs/${orgId}/llm/requests?limit=100${
        requestStatus === "all" ? "" : `&status=${requestStatus}`
      }`
    : null;
  const requestsQuery = useQuery<LlmRequest[]>(requestsPath, { pollMs: 30000 });
  const [providerModal, setProviderModal] = useState(false);
  const [editing, setEditing] = useState<Provider | null>(null);
  const [form, setForm] = useState(emptyForm);
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [health, setHealth] = useState<Record<string, ProviderHealth>>({});

  const providers = providersQuery.data ?? [];
  const analytics = analyticsQuery.data;
  const requests = requestsQuery.data ?? [];

  const buckets = useMemo(() => analytics?.buckets ?? [], [analytics]);
  const maxBucketRequests = Math.max(1, ...buckets.map((bucket) => bucket.requests));

  useEffect(() => {
    if (!providerModal) {
      setEditing(null);
      setForm(emptyForm);
    }
  }, [providerModal]);

  const refresh = () => {
    providersQuery.refresh();
    analyticsQuery.refresh();
    requestsQuery.refresh();
  };

  const openCreate = () => {
    setEditing(null);
    setForm(emptyForm);
    setFormError(null);
    setProviderModal(true);
  };

  const openEdit = (provider: Provider) => {
    setEditing(provider);
    setForm({
      name: provider.name,
      base_url: provider.base_url,
      api_key: "",
      default_model: provider.default_model,
      is_default: provider.is_default,
      enabled: provider.enabled,
    });
    setFormError(null);
    setProviderModal(true);
  };

  const saveProvider = async (event: FormEvent) => {
    event.preventDefault();
    if (!orgId) return;
    setFormError(null);
    setBusy("save");
    const payload: Record<string, unknown> = {
      name: form.name.trim(),
      base_url: form.base_url.trim(),
      default_model: form.default_model.trim(),
      is_default: form.is_default,
      enabled: form.enabled,
    };
    if (form.api_key.trim()) {
      payload.api_key = form.api_key.trim();
    } else if (!editing) {
      payload.api_key = "";
    }
    try {
      if (editing) {
        await api.patch<Provider>(`/orgs/${orgId}/llm/providers/${editing.id}`, payload);
        setMessage("Provider updated.");
      } else {
        await api.post<Provider>(`/orgs/${orgId}/llm/providers`, payload);
        setMessage("Provider created.");
      }
      setProviderModal(false);
      providersQuery.refresh();
    } catch (exc) {
      setFormError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const patchProvider = async (
    provider: Provider,
    payload: Record<string, unknown>,
    label: string
  ) => {
    if (!orgId) return;
    setBusy(`${label}-${provider.id}`);
    setActionError(null);
    try {
      await api.patch<Provider>(`/orgs/${orgId}/llm/providers/${provider.id}`, payload);
      providersQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const checkHealth = async (provider: Provider) => {
    if (!orgId) return;
    setBusy(`health-${provider.id}`);
    setActionError(null);
    try {
      const result = await api.post<ProviderHealth>(
        `/orgs/${orgId}/llm/providers/${provider.id}/health`
      );
      setHealth((current) => ({ ...current, [provider.id]: result }));
      providersQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const deleteProvider = async (provider: Provider) => {
    if (!orgId) return;
    if (!window.confirm(`Delete provider “${provider.name}”?`)) {
      return;
    }
    setBusy(`delete-${provider.id}`);
    setActionError(null);
    try {
      await api.delete(`/orgs/${orgId}/llm/providers/${provider.id}`);
      setMessage("Provider deleted.");
      providersQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const error = providersQuery.error || analyticsQuery.error || requestsQuery.error;

  return (
    <div className="page">
      <PageHeader
        eyebrow="Observability"
        title="LLM telemetry"
        subtitle="Provider health, request ledger, latency percentiles, token usage, and operator-supplied cost estimates."
        actions={
          <>
            <button type="button" className="button button-secondary" onClick={refresh}>
              <RefreshIcon width={16} height={16} />
              Refresh
            </button>
            {canAdmin ? (
              <button type="button" className="button button-primary" onClick={openCreate}>
                <PlusIcon width={16} height={16} />
                Add provider
              </button>
            ) : null}
          </>
        }
      />

      {error ? <ErrorNotice message={error} onRetry={refresh} /> : null}
      {actionError ? <ErrorNotice message={actionError} /> : null}
      {message ? <Notice tone="success">{message}</Notice> : null}

      <section className="stat-grid stat-grid-4">
        <StatCard
          label={`Requests · ${windowHours}h`}
          value={analytics ? formatNumber(analytics.requests) : "—"}
          detail={
            analytics
              ? `${formatNumber(analytics.prompt_tokens)} prompt / ${formatNumber(
                  analytics.completion_tokens
                )} completion tokens`
              : "No telemetry loaded"
          }
          tone="info"
          icon={<LlmIcon width={18} height={18} />}
        />
        <StatCard
          label="Error rate"
          value={analytics ? formatPercent(analytics.error_rate, 2) : "—"}
          detail={analytics ? `${formatNumber(analytics.errors)} errors` : "—"}
          tone={analytics && analytics.error_rate > 0.05 ? "bad" : "good"}
          icon={<AlertIcon width={18} height={18} />}
        />
        <StatCard
          label="p95 latency"
          value={analytics ? `${formatNumber(analytics.p95_latency_ms)} ms` : "—"}
          detail={analytics ? `p50 ${formatNumber(analytics.p50_latency_ms)} ms` : "—"}
          tone="warn"
          icon={<RefreshIcon width={18} height={18} />}
        />
        <StatCard
          label="Estimated cost"
          value={analytics ? formatCurrency(analytics.cost_usd) : "—"}
          detail="Calculated only from configured pricing"
          tone="brand"
          icon={<LlmIcon width={18} height={18} />}
        />
      </section>

      <section className="panel">
        <div className="panel-header">
          <div>
            <h2>Provider analytics</h2>
            <p>Aggregated from platform diagnostics and authenticated telemetry ingest.</p>
          </div>
          <div className="segment">
            {[24, 72, 168].map((hours) => (
              <button
                key={hours}
                type="button"
                className={windowHours === hours ? "active" : ""}
                onClick={() => setWindowHours(hours)}
              >
                {hours === 168 ? "7d" : `${hours}h`}
              </button>
            ))}
          </div>
        </div>
        {analyticsQuery.loading && !analytics ? (
          <Loading label="Loading analytics…" />
        ) : !analytics || analytics.requests === 0 ? (
          <EmptyState
            icon={<LlmIcon width={22} height={22} />}
            title="No LLM requests in this window"
            description="Add a provider or send authenticated telemetry to the ingest endpoint."
          />
        ) : (
          <div className="llm-analytics">
            <div className="chart-block">
              <div className="chart-caption">
                <span>Requests by hour</span>
                <span>
                  {formatNumber(analytics.requests)} total · {formatNumber(analytics.errors)} errors
                </span>
              </div>
              <Sparkline
                values={buckets.map((bucket) => bucket.requests)}
                tone={analytics.errors ? "warn" : "good"}
                ariaLabel="LLM requests by hour"
              />
              <div className="bucket-strip">
                {buckets.slice(-18).map((bucket) => (
                  <div
                    key={bucket.bucket}
                    className={`bucket ${bucket.errors > 0 ? "bucket-error" : ""}`}
                    title={`${formatDay(bucket.bucket)}: ${bucket.requests} requests, ${bucket.errors} errors`}
                  >
                    <span
                      style={{
                        height: `${Math.max(4, (bucket.requests / maxBucketRequests) * 100)}%`,
                      }}
                    />
                  </div>
                ))}
              </div>
            </div>
            <div className="table-wrap">
              <table className="data-table compact">
                <thead>
                  <tr>
                    <th>Provider</th>
                    <th>Model</th>
                    <th>Requests</th>
                    <th>Errors</th>
                    <th>p95</th>
                    <th>Tokens</th>
                    <th>Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {analytics.groups.map((group) => (
                    <tr key={`${group.provider_name}-${group.model}`}>
                      <td>{group.provider_name}</td>
                      <td>{group.model}</td>
                      <td>{formatNumber(group.requests)}</td>
                      <td>
                        {group.errors > 0 ? (
                          <Badge tone="bad">{formatNumber(group.errors)}</Badge>
                        ) : (
                          <Badge tone="good">0</Badge>
                        )}
                      </td>
                      <td>{formatNumber(group.p95_latency_ms)} ms</td>
                      <td>{formatNumber(group.total_tokens)}</td>
                      <td>{formatCurrency(group.cost_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="panel-header">
          <div>
            <h2>Providers</h2>
            <p>API keys are encrypted at rest and never returned by the API.</p>
          </div>
        </div>
        {providersQuery.loading && providers.length === 0 ? (
          <Loading label="Loading providers…" />
        ) : providers.length === 0 ? (
          <EmptyState
            icon={<LlmIcon width={22} height={22} />}
            title="No LLM provider configured"
            description="Deterministic diagnostics still work. Add an OpenAI-compatible endpoint to enable AI enrichment."
            action={
              canAdmin ? (
                <button type="button" className="button button-primary button-small" onClick={openCreate}>
                  Add provider
                </button>
              ) : undefined
            }
          />
        ) : (
          <div className="provider-grid">
            {providers.map((provider) => {
              const liveHealth = health[provider.id];
              const status = liveHealth?.status ?? provider.last_check_status;
              return (
                <article key={provider.id} className="provider-card">
                  <div className="row-title">
                    <div>
                      <h3>{provider.name}</h3>
                      <span className="muted">{provider.kind}</span>
                    </div>
                    <div className="chip-row">
                      {provider.is_default ? <Badge tone="brand">default</Badge> : null}
                      <Badge tone={provider.enabled ? "good" : "muted"}>
                        {provider.enabled ? "enabled" : "disabled"}
                      </Badge>
                    </div>
                  </div>
                  <div className="provider-meta">
                    <span title={provider.base_url}>{provider.base_url}</span>
                    <span>model {provider.default_model}</span>
                    <span>key ····{provider.api_key_last4 || "none"}</span>
                  </div>
                  <div className="provider-health">
                    <StatusBadge status={status} />
                    <span className="muted">
                      {liveHealth
                        ? `${liveHealth.latency_ms} ms · ${timeAgo(liveHealth.checked_at)}`
                        : provider.last_checked_at
                          ? `${provider.last_check_latency_ms ?? "—"} ms · ${timeAgo(
                              provider.last_checked_at
                            )}`
                          : "Not checked yet"}
                    </span>
                  </div>
                  {provider.last_check_error && !liveHealth ? (
                    <span className="danger-text">{provider.last_check_error}</span>
                  ) : null}
                  {liveHealth?.error ? <span className="danger-text">{liveHealth.error}</span> : null}
                  {canAdmin ? (
                    <div className="provider-actions">
                      <button
                        type="button"
                        className="button button-secondary button-small"
                        onClick={() => checkHealth(provider)}
                        disabled={busy === `health-${provider.id}`}
                      >
                        {busy === `health-${provider.id}` ? "Checking…" : "Health check"}
                      </button>
                      <button
                        type="button"
                        className="button button-ghost button-small"
                        onClick={() => openEdit(provider)}
                      >
                        Edit
                      </button>
                      {!provider.is_default && provider.enabled ? (
                        <button
                          type="button"
                          className="button button-ghost button-small"
                          onClick={() =>
                            patchProvider(provider, { is_default: true }, "default")
                          }
                          disabled={busy === `default-${provider.id}`}
                        >
                          Make default
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className="button button-ghost button-small"
                        onClick={() =>
                          patchProvider(provider, { enabled: !provider.enabled }, "toggle")
                        }
                        disabled={busy === `toggle-${provider.id}`}
                      >
                        {provider.enabled ? "Disable" : "Enable"}
                      </button>
                      <button
                        type="button"
                        className="button button-danger-ghost button-small"
                        onClick={() => deleteProvider(provider)}
                        disabled={busy === `delete-${provider.id}`}
                      >
                        Delete
                      </button>
                    </div>
                  ) : null}
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section className="panel">
        <div className="panel-header">
          <div>
            <h2>Request ledger</h2>
            <p>Every AI attempt is recorded, including failures and invalid output.</p>
          </div>
          <label className="select-field">
            <span className="sr-only">Filter by status</span>
            <select
              value={requestStatus}
              onChange={(event) => setRequestStatus(event.target.value)}
            >
              <option value="all">All statuses</option>
              <option value="success">Success</option>
              <option value="error">Error</option>
              <option value="timeout">Timeout</option>
              <option value="cancelled">Cancelled</option>
            </select>
          </label>
        </div>
        {requestsQuery.loading && requests.length === 0 ? (
          <Loading label="Loading request ledger…" />
        ) : requests.length === 0 ? (
          <EmptyState
            title="No LLM requests"
            description="Requests appear when diagnostics use a provider or applications push telemetry."
          />
        ) : (
          <div className="table-wrap">
            <table className="data-table compact">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Provider / model</th>
                  <th>Status</th>
                  <th>Latency</th>
                  <th>Tokens</th>
                  <th>Cost</th>
                  <th>Source</th>
                </tr>
              </thead>
              <tbody>
                {requests.map((request) => (
                  <tr key={request.id}>
                    <td>{timeAgo(request.created_at)}</td>
                    <td>
                      <strong>{request.provider_name}</strong>
                      <span className="muted block">{request.model}</span>
                    </td>
                    <td>
                      <StatusBadge status={request.status} />
                      {request.error_code ? (
                        <span className="muted block">{request.error_code}</span>
                      ) : null}
                    </td>
                    <td>{formatNumber(request.latency_ms)} ms</td>
                    <td>{formatNumber(request.total_tokens)}</td>
                    <td>
                      {request.cost_usd === null
                        ? "—"
                        : formatCurrency(Number(request.cost_usd))}
                    </td>
                    <td>{request.source}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <Modal
        open={providerModal}
        title={editing ? "Edit LLM provider" : "Add LLM provider"}
        description="Only OpenAI-compatible chat completions endpoints are supported."
        onClose={() => setProviderModal(false)}
        footer={
          <>
            <button
              type="button"
              className="button button-ghost"
              onClick={() => setProviderModal(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              form="provider-form"
              className="button button-primary"
              disabled={busy === "save"}
            >
              {busy === "save" ? "Saving…" : editing ? "Save changes" : "Add provider"}
            </button>
          </>
        }
      >
        {formError ? <Notice tone="error">{formError}</Notice> : null}
        <form id="provider-form" className="form-stack" onSubmit={saveProvider}>
          <Field label="Display name">
            <input
              required
              minLength={2}
              maxLength={80}
              value={form.name}
              onChange={(event) =>
                setForm((current) => ({ ...current, name: event.target.value }))
              }
              placeholder="Production OpenAI"
            />
          </Field>
          <Field
            label="Base URL"
            hint="Example: https://api.openai.com/v1. Public endpoints are SSRF-validated and IP-pinned."
          >
            <input
              type="url"
              required
              value={form.base_url}
              onChange={(event) =>
                setForm((current) => ({ ...current, base_url: event.target.value }))
              }
              placeholder="https://api.openai.com/v1"
            />
          </Field>
          <Field
            label={editing ? "API key (leave blank to keep current)" : "API key"}
            hint="Encrypted with Fernet before storage. Only the last four characters are returned."
          >
            <input
              type="password"
              autoComplete="off"
              value={form.api_key}
              onChange={(event) =>
                setForm((current) => ({ ...current, api_key: event.target.value }))
              }
              placeholder={editing ? "Unchanged" : "sk-…"}
            />
          </Field>
          <Field label="Default model">
            <input
              required
              maxLength={120}
              value={form.default_model}
              onChange={(event) =>
                setForm((current) => ({ ...current, default_model: event.target.value }))
              }
              placeholder="gpt-4o-mini"
            />
          </Field>
          <div className="checkbox-row">
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={form.enabled}
                onChange={(event) =>
                  setForm((current) => ({ ...current, enabled: event.target.checked }))
                }
              />
              <span>Enabled</span>
            </label>
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={form.is_default}
                onChange={(event) =>
                  setForm((current) => ({ ...current, is_default: event.target.checked }))
                }
              />
              <span>Use as default provider</span>
            </label>
          </div>
          <div className="check-row-simple">
            <CheckIcon width={16} height={16} />
            <span>
              Inputs are minimized, output is schema-validated, and failures never fail the
              underlying diagnostic.
            </span>
          </div>
        </form>
      </Modal>
    </div>
  );
}
