import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api, errorMessage } from "../api/client";
import type { Incident, Monitor, MonitorCheck, Target } from "../api/types";
import { useAuth } from "../auth/AuthProvider";
import {
  AlertIcon,
  MonitorIcon,
  PlusIcon,
  RefreshIcon,
  TargetIcon,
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
import { formatNumber, severityTone, timeAgo, titleCase } from "../utils/format";

export default function MonitorsPage() {
  const { orgId, canWrite, canAdmin } = useAuth();
  const monitorsQuery = useQuery<Monitor[]>(
    orgId ? `/orgs/${orgId}/monitors` : null,
    { pollMs: 15000 }
  );
  const targetsQuery = useQuery<Target[]>(orgId ? `/orgs/${orgId}/targets` : null);
  const incidentsQuery = useQuery<Incident[]>(
    orgId ? `/orgs/${orgId}/incidents?limit=200` : null,
    { pollMs: 15000 }
  );
  const [selectedMonitorId, setSelectedMonitorId] = useState<string | null>(null);
  const checksQuery = useQuery<MonitorCheck[]>(
    orgId && selectedMonitorId
      ? `/orgs/${orgId}/monitors/${selectedMonitorId}/checks?limit=80`
      : null,
    { pollMs: selectedMonitorId ? 15000 : 0 }
  );
  const [createOpen, setCreateOpen] = useState(false);
  const [incidentFilter, setIncidentFilter] = useState<"open" | "all">("open");
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [form, setForm] = useState({
    target_id: "",
    name: "",
    interval_seconds: 300,
    timeout_seconds: 10,
    expected: "200",
    latency_threshold_ms: 1500,
  });

  const monitors = monitorsQuery.data ?? [];
  const targets = targetsQuery.data ?? [];
  const incidents = incidentsQuery.data ?? [];
  const selectedMonitor = monitors.find((monitor) => monitor.id === selectedMonitorId) ?? null;
  const targetFor = (targetId: string) => targets.find((target) => target.id === targetId);
  const monitoredTargetIds = useMemo(
    () => new Set(monitors.map((monitor) => monitor.target_id)),
    [monitors]
  );
  const availableTargets = targets.filter(
    (target) => target.authorized && target.enabled && !monitoredTargetIds.has(target.id)
  );
  const filteredIncidents =
    incidentFilter === "open"
      ? incidents.filter((incident) => incident.status === "open")
      : incidents;

  const counts = {
    up: monitors.filter((monitor) => monitor.status === "up").length,
    degraded: monitors.filter((monitor) => monitor.status === "degraded").length,
    down: monitors.filter((monitor) => monitor.status === "down").length,
    paused: monitors.filter((monitor) => monitor.status === "paused").length,
  };

  useEffect(() => {
    if (monitors.length > 0 && (!selectedMonitorId || !monitors.some((m) => m.id === selectedMonitorId))) {
      setSelectedMonitorId(monitors[0].id);
    }
  }, [monitors, selectedMonitorId]);

  const refresh = () => {
    monitorsQuery.refresh();
    targetsQuery.refresh();
    incidentsQuery.refresh();
    checksQuery.refresh();
  };

  const openCreate = () => {
    setFormError(null);
    setForm((current) => ({
      ...current,
      target_id: current.target_id || availableTargets[0]?.id || "",
    }));
    setCreateOpen(true);
  };

  const createMonitor = async (event: FormEvent) => {
    event.preventDefault();
    if (!orgId) return;
    setFormError(null);
    const codes = form.expected
      .split(",")
      .map((item) => Number.parseInt(item.trim(), 10))
      .filter((item) => Number.isFinite(item));
    if (codes.length === 0) {
      setFormError("Provide at least one expected HTTP status code.");
      return;
    }
    setBusy("create");
    try {
      await api.post<Monitor>(`/orgs/${orgId}/targets/${form.target_id}/monitor`, {
        name: form.name.trim() || undefined,
        interval_seconds: form.interval_seconds,
        timeout_seconds: form.timeout_seconds,
        expected_status_codes: codes,
        latency_threshold_ms: form.latency_threshold_ms,
      });
      setCreateOpen(false);
      setMessage("Monitor created. The worker will claim it on its next pass.");
      refresh();
    } catch (exc) {
      setFormError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const checkNow = async (monitor: Monitor) => {
    if (!orgId) return;
    setBusy(`check-${monitor.id}`);
    setActionError(null);
    try {
      await api.post(`/orgs/${orgId}/monitors/${monitor.id}/check`);
      setMessage(`Check requested for ${monitor.name}.`);
      monitorsQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const toggleMonitor = async (monitor: Monitor) => {
    if (!orgId) return;
    setBusy(`toggle-${monitor.id}`);
    setActionError(null);
    try {
      await api.patch(`/orgs/${orgId}/monitors/${monitor.id}`, {
        enabled: !monitor.enabled,
      });
      monitorsQuery.refresh();
      targetsQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const deleteMonitor = async (monitor: Monitor) => {
    if (!orgId) return;
    if (!window.confirm(`Delete monitor “${monitor.name}”? Check history and incidents are removed.`)) {
      return;
    }
    setBusy(`delete-${monitor.id}`);
    setActionError(null);
    try {
      await api.delete(`/orgs/${orgId}/monitors/${monitor.id}`);
      setMessage("Monitor deleted.");
      setSelectedMonitorId(null);
      refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const resolveIncident = async (incident: Incident) => {
    if (!orgId) return;
    setBusy(`incident-${incident.id}`);
    try {
      await api.post(`/orgs/${orgId}/incidents/${incident.id}/resolve`);
      incidentsQuery.refresh();
      monitorsQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const loading = monitorsQuery.loading || targetsQuery.loading || incidentsQuery.loading;
  const error = monitorsQuery.error || targetsQuery.error || incidentsQuery.error;

  return (
    <div className="page">
      <PageHeader
        eyebrow="Availability"
        title="Monitors & incidents"
        subtitle="Authorized HTTP checks with atomic scheduling, state transitions, and incident history."
        actions={
          <>
            <button type="button" className="button button-secondary" onClick={refresh}>
              <RefreshIcon width={16} height={16} />
              Refresh
            </button>
            {canWrite ? (
              <button type="button" className="button button-primary" onClick={openCreate}>
                <PlusIcon width={16} height={16} />
                New monitor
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
          label="Monitors up"
          value={formatNumber(counts.up)}
          detail={`${monitors.length} configured`}
          tone="good"
          icon={<MonitorIcon width={18} height={18} />}
        />
        <StatCard
          label="Degraded"
          value={formatNumber(counts.degraded)}
          detail="Latency above budget"
          tone="warn"
          icon={<AlertIcon width={18} height={18} />}
        />
        <StatCard
          label="Down"
          value={formatNumber(counts.down)}
          detail="Failure threshold reached"
          tone="bad"
          icon={<AlertIcon width={18} height={18} />}
        />
        <StatCard
          label="Paused"
          value={formatNumber(counts.paused)}
          detail="Not currently scheduled"
          tone="muted"
          icon={<MonitorIcon width={18} height={18} />}
        />
      </section>

      {loading && monitors.length === 0 ? (
        <Loading label="Loading monitors…" />
      ) : monitors.length === 0 ? (
        <EmptyState
          icon={<MonitorIcon width={24} height={24} />}
          title="No monitors configured"
          description="Add an authorized target, then create an HTTP monitor with a latency budget."
          action={
            canWrite ? (
              <button
                type="button"
                className="button button-primary button-small"
                onClick={openCreate}
                disabled={availableTargets.length === 0}
              >
                New monitor
              </button>
            ) : undefined
          }
        />
      ) : (
        <div className="content-two-column">
          <section className="panel">
            <div className="panel-header">
              <div>
                <h2>Monitored targets</h2>
                <p>Select a monitor to inspect its most recent checks.</p>
              </div>
            </div>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Monitor</th>
                    <th>Status</th>
                    <th>Latency</th>
                    <th>Last check</th>
                    <th aria-label="Actions" />
                  </tr>
                </thead>
                <tbody>
                  {monitors.map((monitor) => {
                    const target = targetFor(monitor.target_id);
                    return (
                      <tr
                        key={monitor.id}
                        className={monitor.id === selectedMonitorId ? "selected-row" : ""}
                      >
                        <td>
                          <button
                            type="button"
                            className="table-link button-reset"
                            onClick={() => setSelectedMonitorId(monitor.id)}
                          >
                            <strong>{monitor.name}</strong>
                            <span>{target?.host ?? "Missing target"}</span>
                          </button>
                        </td>
                        <td>
                          <StatusBadge status={monitor.status} />
                          {monitor.consecutive_failures > 0 ? (
                            <span className="muted block">
                              {monitor.consecutive_failures} failure(s)
                            </span>
                          ) : null}
                        </td>
                        <td>
                          {monitor.last_latency_ms === null ? (
                            <span className="muted">—</span>
                          ) : (
                            <div>
                              <strong>{formatNumber(monitor.last_latency_ms)} ms</strong>
                              <span className="muted block">
                                HTTP {monitor.last_status_code ?? "—"}
                              </span>
                            </div>
                          )}
                        </td>
                        <td>
                          <span className="muted">{timeAgo(monitor.last_checked_at)}</span>
                          <span className="muted block">
                            every {monitor.interval_seconds}s
                          </span>
                        </td>
                        <td>
                          <div className="table-actions">
                            {canWrite ? (
                              <>
                                <button
                                  type="button"
                                  className="button button-ghost button-small"
                                  onClick={() => checkNow(monitor)}
                                  disabled={busy === `check-${monitor.id}` || !monitor.enabled}
                                >
                                  Check
                                </button>
                                <button
                                  type="button"
                                  className="button button-ghost button-small"
                                  onClick={() => toggleMonitor(monitor)}
                                  disabled={busy === `toggle-${monitor.id}`}
                                >
                                  {monitor.enabled ? "Pause" : "Resume"}
                                </button>
                              </>
                            ) : null}
                            {canAdmin ? (
                              <button
                                type="button"
                                className="button button-danger-ghost button-small"
                                onClick={() => deleteMonitor(monitor)}
                                disabled={busy === `delete-${monitor.id}`}
                              >
                                Delete
                              </button>
                            ) : null}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {selectedMonitor ? (
              <div className="subsection">
                <div className="subsection-header">
                  <div>
                    <h3>Check history · {selectedMonitor.name}</h3>
                    <p className="muted">
                      Expected {selectedMonitor.expected_status_codes.join(", ")} · latency budget{" "}
                      {selectedMonitor.latency_threshold_ms} ms · timeout {selectedMonitor.timeout_seconds}s
                    </p>
                  </div>
                  {targetFor(selectedMonitor.target_id) ? (
                    <Link
                      to={`/targets/${selectedMonitor.target_id}`}
                      className="text-link"
                    >
                      Open target
                    </Link>
                  ) : null}
                </div>
                {checksQuery.loading && !checksQuery.data ? (
                  <Loading label="Loading checks…" />
                ) : checksQuery.error ? (
                  <ErrorNotice message={checksQuery.error} onRetry={checksQuery.refresh} />
                ) : (checksQuery.data ?? []).length === 0 ? (
                  <EmptyState
                    title="No checks yet"
                    description="The worker has not executed this monitor."
                  />
                ) : (
                  <CheckHistory checks={checksQuery.data ?? []} />
                )}
              </div>
            ) : null}
          </section>

          <aside className="panel">
            <div className="panel-header">
              <div>
                <h2>Incidents</h2>
                <p>Opened when a monitor crosses its budget.</p>
              </div>
              <div className="segment">
                <button
                  type="button"
                  className={incidentFilter === "open" ? "active" : ""}
                  onClick={() => setIncidentFilter("open")}
                >
                  Open
                </button>
                <button
                  type="button"
                  className={incidentFilter === "all" ? "active" : ""}
                  onClick={() => setIncidentFilter("all")}
                >
                  All
                </button>
              </div>
            </div>
            {filteredIncidents.length === 0 ? (
              <EmptyState
                icon={<AlertIcon width={22} height={22} />}
                title={incidentFilter === "open" ? "No open incidents" : "No incidents recorded"}
                description="Incidents appear when failure thresholds are reached."
              />
            ) : (
              <ul className="incident-list">
                {filteredIncidents.map((incident) => {
                  const monitor = monitors.find((item) => item.id === incident.monitor_id);
                  return (
                    <li key={incident.id} className="incident-item">
                      <div className="row-title">
                        <div>
                          <Badge tone={severityTone(incident.severity)}>
                            {incident.severity}
                          </Badge>{" "}
                          <StatusBadge status={incident.status} />
                        </div>
                        <span className="muted">{timeAgo(incident.opened_at)}</span>
                      </div>
                      <strong>{monitor?.name ?? "Monitor"}</strong>
                      <p>{incident.reason}</p>
                      <div className="incident-actions">
                        <span className="muted">
                          {incident.resolved_at
                            ? `Resolved ${timeAgo(incident.resolved_at)}`
                            : "Unresolved"}
                        </span>
                        {incident.status === "open" && canWrite ? (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => resolveIncident(incident)}
                            disabled={busy === `incident-${incident.id}`}
                          >
                            Resolve
                          </button>
                        ) : null}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </aside>
        </div>
      )}

      <Modal
        open={createOpen}
        title="Create HTTP monitor"
        description="Monitoring is only allowed for authorized, enabled targets."
        onClose={() => setCreateOpen(false)}
        footer={
          <>
            <button
              type="button"
              className="button button-ghost"
              onClick={() => setCreateOpen(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              form="monitor-form"
              className="button button-primary"
              disabled={busy === "create"}
            >
              {busy === "create" ? "Creating…" : "Create monitor"}
            </button>
          </>
        }
      >
        {formError ? <Notice tone="error">{formError}</Notice> : null}
        {availableTargets.length === 0 ? (
          <EmptyState
            icon={<TargetIcon width={22} height={22} />}
            title="No eligible targets"
            description="Targets must be authorized, enabled, and not already monitored."
            action={
              <Link to="/targets" className="button button-secondary button-small">
                Manage targets
              </Link>
            }
          />
        ) : (
          <form id="monitor-form" className="form-stack" onSubmit={createMonitor}>
            <Field label="Target">
              <select
                value={form.target_id}
                onChange={(event) =>
                  setForm((current) => ({ ...current, target_id: event.target.value }))
                }
                required
              >
                {availableTargets.map((target) => (
                  <option key={target.id} value={target.id}>
                    {target.name} · {target.host}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Monitor name" hint="Optional. Defaults to the target name.">
              <input
                value={form.name}
                maxLength={120}
                onChange={(event) =>
                  setForm((current) => ({ ...current, name: event.target.value }))
                }
                placeholder="Primary endpoint"
              />
            </Field>
            <div className="form-grid">
              <Field label="Interval (seconds)" hint="Server minimum: 60 seconds.">
                <input
                  type="number"
                  min={60}
                  max={86400}
                  value={form.interval_seconds}
                  onChange={(event) =>
                    setForm((current) => ({
                      ...current,
                      interval_seconds: Number(event.target.value),
                    }))
                  }
                />
              </Field>
              <Field label="Timeout (seconds)">
                <input
                  type="number"
                  min={1}
                  max={60}
                  value={form.timeout_seconds}
                  onChange={(event) =>
                    setForm((current) => ({
                      ...current,
                      timeout_seconds: Number(event.target.value),
                    }))
                  }
                />
              </Field>
            </div>
            <div className="form-grid">
              <Field label="Expected status codes" hint="Comma-separated, e.g. 200, 204.">
                <input
                  value={form.expected}
                  onChange={(event) =>
                    setForm((current) => ({ ...current, expected: event.target.value }))
                  }
                />
              </Field>
              <Field label="Latency budget (ms)" hint="Above this value becomes degraded.">
                <input
                  type="number"
                  min={50}
                  max={60000}
                  value={form.latency_threshold_ms}
                  onChange={(event) =>
                    setForm((current) => ({
                      ...current,
                      latency_threshold_ms: Number(event.target.value),
                    }))
                  }
                />
              </Field>
            </div>
          </form>
        )}
      </Modal>
    </div>
  );
}

function CheckHistory({ checks }: { checks: MonitorCheck[] }) {
  const chronological = [...checks].reverse();
  const latencies = chronological
    .map((check) => check.latency_ms)
    .filter((value): value is number => value !== null);
  return (
    <div className="check-history">
      <div className="check-history-chart">
        <div>
          <span className="metric-label">Latency trend</span>
          <strong>
            {latencies.length ? `${formatNumber(latencies[latencies.length - 1])} ms` : "—"}
          </strong>
        </div>
        <Sparkline
          values={latencies}
          tone={checks[0]?.status === "down" ? "bad" : "good"}
          ariaLabel="Monitor latency trend"
        />
      </div>
      <div className="check-timeline">
        {checks.map((check) => (
          <div key={check.id} className="check-timeline-item">
            <span className={`timeline-dot dot-${check.status}`} />
            <div className="grow">
              <div className="row-title">
                <StatusBadge status={check.status} />
                <span className="muted">{timeAgo(check.checked_at)}</span>
              </div>
              <span className="muted">
                HTTP {check.status_code ?? "—"} · {check.latency_ms ?? "—"} ms
                {check.error ? ` · ${check.error}` : ""}
              </span>
            </div>
            <Badge tone="muted">{titleCase(check.status)}</Badge>
          </div>
        ))}
      </div>
    </div>
  );
}
