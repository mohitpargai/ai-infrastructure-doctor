import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";

import { api, errorMessage } from "../api/client";
import type {
  DiagnosticRun,
  DiagnosticRunDetail,
  Incident,
  Monitor,
  Target,
} from "../api/types";
import { useAuth } from "../auth/AuthProvider";
import {
  CheckIcon,
  ExternalIcon,
  MonitorIcon,
  RefreshIcon,
  ShieldIcon,
} from "../components/Icons";
import {
  Badge,
  EmptyState,
  ErrorNotice,
  Field,
  Loading,
  Notice,
  PageHeader,
  ScoreRing,
  StatusBadge,
} from "../components/ui";
import { useQuery } from "../hooks/useQuery";
import {
  formatDate,
  formatDuration,
  formatNumber,
  severityTone,
  statusTone,
  timeAgo,
  titleCase,
} from "../utils/format";

type RunTab = "overview" | "checks" | "findings" | "ai";
type Dict = Record<string, unknown>;

function text(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "string" ? value : String(value);
}

function arrayOfDict(value: unknown): Dict[] {
  return Array.isArray(value) ? (value.filter((item) => item && typeof item === "object") as Dict[]) : [];
}

export default function TargetDetailPage() {
  const { targetId } = useParams<{ targetId: string }>();
  const { orgId, canWrite } = useAuth();
  const targetQuery = useQuery<Target>(
    orgId && targetId ? `/orgs/${orgId}/targets/${targetId}` : null
  );
  const runsQuery = useQuery<DiagnosticRun[]>(
    orgId && targetId ? `/orgs/${orgId}/targets/${targetId}/diagnostics?limit=30` : null,
    { pollMs: 4000 }
  );
  const monitorQuery = useQuery<Monitor>(
    orgId && targetId ? `/orgs/${orgId}/targets/${targetId}/monitor` : null
  );
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const runs = runsQuery.data ?? [];
  const hasActiveRun = runs.some((run) => ["queued", "running"].includes(run.status));
  const selectedRun = runs.find((run) => run.id === selectedRunId) ?? null;
  const detailQuery = useQuery<DiagnosticRunDetail>(
    orgId && selectedRunId ? `/orgs/${orgId}/diagnostics/${selectedRunId}` : null,
    {
      pollMs:
        hasActiveRun || (selectedRun && ["queued", "running"].includes(selectedRun.status))
          ? 2500
          : 0,
    }
  );
  const incidentsQuery = useQuery<Incident[]>(
    orgId && monitorQuery.data
      ? `/orgs/${orgId}/monitors/${monitorQuery.data.id}/incidents?limit=10`
      : null
  );
  const [tab, setTab] = useState<RunTab>("overview");
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [monitorForm, setMonitorForm] = useState({
    name: "",
    interval_seconds: 300,
    timeout_seconds: 10,
    expected: "200",
    latency_threshold_ms: 1500,
  });
  const [monitorFormError, setMonitorFormError] = useState<string | null>(null);

  useEffect(() => {
    if (runs.length > 0 && !runs.some((run) => run.id === selectedRunId)) {
      setSelectedRunId(runs[0].id);
    }
  }, [runs, selectedRunId]);

  useEffect(() => {
    setTab("overview");
  }, [selectedRunId]);

  const target = targetQuery.data;
  const monitor = monitorQuery.data;
  const monitorMissing =
    Boolean(monitorQuery.error) && monitorQuery.error?.toLowerCase().includes("not found");
  const detail = detailQuery.data;

  const refreshAll = () => {
    targetQuery.refresh();
    runsQuery.refresh();
    monitorQuery.refresh();
    incidentsQuery.refresh();
  };

  const runDiagnostic = async () => {
    if (!orgId || !target) return;
    setBusy("run");
    setActionError(null);
    setMessage(null);
    try {
      const run = await api.post<DiagnosticRun>(
        `/orgs/${orgId}/targets/${target.id}/diagnostics`
      );
      setSelectedRunId(run.id);
      runsQuery.refresh();
      setMessage("Diagnostic queued. Results appear as soon as a worker claims the run.");
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const authorizeTarget = async () => {
    if (!orgId || !target) return;
    setBusy("authorize");
    setActionError(null);
    try {
      await api.patch(`/orgs/${orgId}/targets/${target.id}`, { authorized: true });
      targetQuery.refresh();
      setMessage("Target authorization recorded.");
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const createMonitor = async (event: FormEvent) => {
    event.preventDefault();
    if (!orgId || !target) return;
    setBusy("monitor");
    setMonitorFormError(null);
    const codes = monitorForm.expected
      .split(",")
      .map((item) => Number.parseInt(item.trim(), 10))
      .filter((item) => Number.isFinite(item));
    if (codes.length === 0) {
      setMonitorFormError("Provide at least one expected HTTP status code.");
      setBusy(null);
      return;
    }
    try {
      await api.post<Monitor>(`/orgs/${orgId}/targets/${target.id}/monitor`, {
        name: monitorForm.name.trim() || target.name,
        interval_seconds: monitorForm.interval_seconds,
        timeout_seconds: monitorForm.timeout_seconds,
        expected_status_codes: codes,
        latency_threshold_ms: monitorForm.latency_threshold_ms,
      });
      monitorQuery.refresh();
      targetQuery.refresh();
      setMessage("Monitor created. It will be checked by the monitoring worker.");
    } catch (exc) {
      setMonitorFormError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const toggleMonitor = async () => {
    if (!orgId || !monitor) return;
    setBusy("toggle");
    setActionError(null);
    try {
      await api.patch(`/orgs/${orgId}/monitors/${monitor.id}`, {
        enabled: !monitor.enabled,
      });
      monitorQuery.refresh();
      targetQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const checkNow = async () => {
    if (!orgId || !monitor) return;
    setBusy("check");
    setActionError(null);
    try {
      await api.post(`/orgs/${orgId}/monitors/${monitor.id}/check`);
      setMessage("Check requested. The worker will run it on its next pass.");
      monitorQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const resolveIncident = async (incidentId: string) => {
    if (!orgId) return;
    setBusy(incidentId);
    try {
      await api.post(`/orgs/${orgId}/incidents/${incidentId}/resolve`);
      incidentsQuery.refresh();
      monitorQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  if (targetQuery.loading && !target) {
    return <Loading label="Loading target…" />;
  }
  if (targetQuery.error || !target) {
    return (
      <div className="page">
        <ErrorNotice
          message={targetQuery.error ?? "Target not found"}
          onRetry={targetQuery.refresh}
        />
        <Link to="/targets" className="button button-secondary">
          Back to targets
        </Link>
      </div>
    );
  }

  return (
    <div className="page">
      <PageHeader
        eyebrow="Target detail"
        title={target.name}
        subtitle={
          <span className="inline-subtitle">
            <a href={target.url} target="_blank" rel="noreferrer noopener">
              {target.url} <ExternalIcon width={13} height={13} />
            </a>
            <span>·</span>
            <span>Added {formatDate(target.created_at)}</span>
          </span>
        }
        actions={
          <>
            <button type="button" className="button button-secondary" onClick={refreshAll}>
              <RefreshIcon width={16} height={16} />
              Refresh
            </button>
            {canWrite && !target.authorized ? (
              <button
                type="button"
                className="button button-secondary"
                onClick={authorizeTarget}
                disabled={busy === "authorize"}
              >
                <ShieldIcon width={16} height={16} />
                {busy === "authorize" ? "Authorizing…" : "Authorize target"}
              </button>
            ) : null}
            {canWrite ? (
              <button
                type="button"
                className="button button-primary"
                onClick={runDiagnostic}
                disabled={!target.authorized || !target.enabled || busy === "run"}
              >
                {busy === "run" ? "Queuing…" : "Run diagnostic"}
              </button>
            ) : null}
          </>
        }
      />

      {actionError ? <ErrorNotice message={actionError} /> : null}
      {message ? <Notice tone="info">{message}</Notice> : null}
      {!target.authorized ? (
        <Notice tone="warning">
          Diagnostics and monitoring are locked until the authorization attestation is recorded.
        </Notice>
      ) : null}

      <section className="target-summary">
        <div className="target-score">
          <ScoreRing score={target.last_score} size={78} label="score" />
          <div>
            <span className="muted">Latest diagnostic</span>
            <strong>
              {target.last_run_status ? titleCase(target.last_run_status) : "Not run yet"}
            </strong>
            <span className="muted">{timeAgo(target.last_run_at)}</span>
          </div>
        </div>
        <div className="target-facts">
          <div>
            <span>Host</span>
            <strong>{target.host}</strong>
          </div>
          <div>
            <span>Monitoring</span>
            {target.monitor_status ? (
              <StatusBadge status={target.monitor_status} />
            ) : (
              <Badge tone="muted">Off</Badge>
            )}
          </div>
          <div>
            <span>Authorization</span>
            {target.authorized ? (
              <Badge tone="good">Attested</Badge>
            ) : (
              <Badge tone="warn">Required</Badge>
            )}
          </div>
          <div>
            <span>Target state</span>
            <Badge tone={target.enabled ? "good" : "muted"}>
              {target.enabled ? "Enabled" : "Disabled"}
            </Badge>
          </div>
        </div>
      </section>

      <div className="detail-layout">
        <div className="stack">
          <section className="panel run-panel">
            {runsQuery.error ? (
              <ErrorNotice message={runsQuery.error} onRetry={runsQuery.refresh} />
            ) : runs.length === 0 ? (
              <EmptyState
                icon={<MonitorIcon width={24} height={24} />}
                title="No diagnostic runs yet"
                description="Run a diagnostic to collect DNS, TLS, HTTP, content, security, and availability evidence."
                action={
                  canWrite && target.authorized ? (
                    <button
                      type="button"
                      className="button button-primary button-small"
                      onClick={runDiagnostic}
                    >
                      Run first diagnostic
                    </button>
                  ) : undefined
                }
              />
            ) : (
              <>
                <div className="run-toolbar">
                  <div>
                    <span className="eyebrow">Selected run</span>
                    <h2>
                      {selectedRun ? formatDate(selectedRun.created_at) : "Select a run"}
                    </h2>
                  </div>
                  {selectedRun ? (
                    <div className="run-toolbar-badges">
                      <StatusBadge status={selectedRun.status} />
                      <Badge tone="muted">AI {selectedRun.ai_status}</Badge>
                      {selectedRun.score !== null ? (
                        <Badge
                          tone={
                            selectedRun.score >= 85
                              ? "good"
                              : selectedRun.score >= 65
                                ? "warn"
                                : "bad"
                          }
                        >
                          {selectedRun.score} / 100
                        </Badge>
                      ) : null}
                    </div>
                  ) : null}
                </div>

                {hasActiveRun ? (
                  <Notice tone="info">A diagnostic is queued or running; this view refreshes automatically.</Notice>
                ) : null}

                {detailQuery.loading && !detail ? (
                  <Loading label="Loading run detail…" />
                ) : detailQuery.error ? (
                  <ErrorNotice message={detailQuery.error} onRetry={detailQuery.refresh} />
                ) : detail ? (
                  <RunDetailView detail={detail} tab={tab} setTab={setTab} />
                ) : null}
              </>
            )}
          </section>
        </div>

        <aside className="stack">
          <section className="panel">
            <div className="panel-header">
              <div>
                <h2>Monitoring</h2>
                <p>Authorized HTTP availability and latency.</p>
              </div>
              {monitor ? <StatusBadge status={monitor.status} /> : null}
            </div>
            {monitor ? (
              <div className="monitor-block">
                <div className="metric-row">
                  <div>
                    <span className="metric-label">Latency</span>
                    <strong>
                      {monitor.last_latency_ms === null
                        ? "—"
                        : `${formatNumber(monitor.last_latency_ms)} ms`}
                    </strong>
                  </div>
                  <div>
                    <span className="metric-label">HTTP</span>
                    <strong>{monitor.last_status_code ?? "—"}</strong>
                  </div>
                  <div>
                    <span className="metric-label">Interval</span>
                    <strong>{monitor.interval_seconds}s</strong>
                  </div>
                </div>
                <div className="stack-tight">
                  <span className="muted">Last checked {timeAgo(monitor.last_checked_at)}</span>
                  <span className="muted">
                    Expected {monitor.expected_status_codes.join(", ")} · latency budget{" "}
                    {monitor.latency_threshold_ms} ms
                  </span>
                  {monitor.last_error ? (
                    <span className="danger-text">{monitor.last_error}</span>
                  ) : null}
                </div>
                {canWrite ? (
                  <div className="button-row">
                    <button
                      type="button"
                      className="button button-secondary button-small"
                      onClick={checkNow}
                      disabled={busy === "check" || !monitor.enabled}
                    >
                      Check now
                    </button>
                    <button
                      type="button"
                      className="button button-ghost button-small"
                      onClick={toggleMonitor}
                      disabled={busy === "toggle"}
                    >
                      {monitor.enabled ? "Pause" : "Resume"}
                    </button>
                  </div>
                ) : null}
                {incidentsQuery.data && incidentsQuery.data.length > 0 ? (
                  <div className="incident-mini-list">
                    <div className="mini-heading">Recent incidents</div>
                    {incidentsQuery.data.slice(0, 4).map((incident) => (
                      <div key={incident.id} className="incident-mini">
                        <div>
                          <Badge tone={severityTone(incident.severity)}>
                            {incident.severity}
                          </Badge>
                          <span>{incident.reason}</span>
                        </div>
                        <span className="muted">{timeAgo(incident.opened_at)}</span>
                        {incident.status === "open" && canWrite ? (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => resolveIncident(incident.id)}
                            disabled={busy === incident.id}
                          >
                            Resolve
                          </button>
                        ) : null}
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : monitorMissing ? (
              canWrite ? (
                <form className="form-stack" onSubmit={createMonitor}>
                  {monitorFormError ? <Notice tone="error">{monitorFormError}</Notice> : null}
                  <Field label="Monitor name">
                    <input
                      value={monitorForm.name}
                      onChange={(event) =>
                        setMonitorForm((current) => ({ ...current, name: event.target.value }))
                      }
                      placeholder={target.name}
                      maxLength={120}
                    />
                  </Field>
                  <div className="form-grid">
                    <Field label="Interval (s)">
                      <input
                        type="number"
                        min={60}
                        max={86400}
                        value={monitorForm.interval_seconds}
                        onChange={(event) =>
                          setMonitorForm((current) => ({
                            ...current,
                            interval_seconds: Number(event.target.value),
                          }))
                        }
                      />
                    </Field>
                    <Field label="Timeout (s)">
                      <input
                        type="number"
                        min={1}
                        max={60}
                        value={monitorForm.timeout_seconds}
                        onChange={(event) =>
                          setMonitorForm((current) => ({
                            ...current,
                            timeout_seconds: Number(event.target.value),
                          }))
                        }
                      />
                    </Field>
                  </div>
                  <div className="form-grid">
                    <Field label="Expected status codes">
                      <input
                        value={monitorForm.expected}
                        onChange={(event) =>
                          setMonitorForm((current) => ({
                            ...current,
                            expected: event.target.value,
                          }))
                        }
                        placeholder="200, 204"
                      />
                    </Field>
                    <Field label="Latency budget (ms)">
                      <input
                        type="number"
                        min={50}
                        max={60000}
                        value={monitorForm.latency_threshold_ms}
                        onChange={(event) =>
                          setMonitorForm((current) => ({
                            ...current,
                            latency_threshold_ms: Number(event.target.value),
                          }))
                        }
                      />
                    </Field>
                  </div>
                  <button
                    type="submit"
                    className="button button-primary button-block"
                    disabled={busy === "monitor" || !target.authorized}
                  >
                    {busy === "monitor" ? "Creating…" : "Create monitor"}
                  </button>
                </form>
              ) : (
                <EmptyState title="No monitor" description="An operator can add monitoring." />
              )
            ) : monitorQuery.loading ? (
              <Loading label="Loading monitor…" />
            ) : (
              <ErrorNotice message={monitorQuery.error ?? "Monitor unavailable"} />
            )}
          </section>

          <section className="panel">
            <div className="panel-header">
              <div>
                <h2>Run history</h2>
                <p>Newest first. Select a run to inspect evidence.</p>
              </div>
            </div>
            {runs.length === 0 ? (
              <EmptyState title="No runs" description="Diagnostics will appear here." />
            ) : (
              <div className="run-list">
                {runs.map((run) => (
                  <button
                    type="button"
                    key={run.id}
                    className={`run-list-item ${run.id === selectedRunId ? "active" : ""}`}
                    onClick={() => setSelectedRunId(run.id)}
                  >
                    <div className="run-list-top">
                      <StatusBadge status={run.status} />
                      <span>{timeAgo(run.created_at)}</span>
                    </div>
                    <div className="run-list-bottom">
                      <strong>{run.score === null ? "No score" : `${run.score} / 100`}</strong>
                      <span>{run.grade ? `Grade ${run.grade}` : "—"}</span>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </section>
        </aside>
      </div>
    </div>
  );
}

function RunDetailView({
  detail,
  tab,
  setTab,
}: {
  detail: DiagnosticRunDetail;
  tab: RunTab;
  setTab: (tab: RunTab) => void;
}) {
  const tabs: { id: RunTab; label: string; count?: number }[] = [
    { id: "overview", label: "Overview" },
    { id: "checks", label: "Checks", count: detail.checks.length },
    { id: "findings", label: "Findings", count: detail.findings.length },
    { id: "ai", label: "AI analysis" },
  ];
  return (
    <div className="run-detail">
      <div className="run-hero">
        <ScoreRing score={detail.score} size={92} label={detail.grade ? `grade ${detail.grade}` : "score"} />
        <div className="run-hero-copy">
          <div className="run-hero-badges">
            <StatusBadge status={detail.status} />
            <Badge tone="muted">Trigger: {detail.trigger}</Badge>
            <Badge tone={statusTone(detail.ai_status)}>AI: {detail.ai_status}</Badge>
          </div>
          <p>{detail.summary ?? "No summary is available for this run."}</p>
          <div className="run-meta">
            <span>Duration {formatDuration(detail.duration_ms)}</span>
            <span>Started {formatDate(detail.started_at)}</span>
            <span>Finished {formatDate(detail.finished_at)}</span>
          </div>
          {detail.error ? <Notice tone="error">{detail.error}</Notice> : null}
        </div>
      </div>

      <div className="tabs" role="tablist" aria-label="Run detail sections">
        {tabs.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            className={`tab ${tab === item.id ? "active" : ""}`}
            onClick={() => setTab(item.id)}
          >
            {item.label}
            {item.count !== undefined ? <span>{item.count}</span> : null}
          </button>
        ))}
      </div>

      {tab === "overview" ? <OverviewTab detail={detail} /> : null}
      {tab === "checks" ? <ChecksTab checks={detail.checks} /> : null}
      {tab === "findings" ? <FindingsTab findings={detail.findings} /> : null}
      {tab === "ai" ? <AiTab detail={detail} /> : null}
    </div>
  );
}

function OverviewTab({ detail }: { detail: DiagnosticRunDetail }) {
  const causes = arrayOfDict(detail.root_causes);
  return (
    <div className="stack">
      <section>
        <h3 className="section-title">Root causes</h3>
        <p className="muted">
          Confirmed causes match a deterministic rule with at least 90% confidence. Potential
          causes are lower-confidence hypotheses and still need verification. AI-generated causes
          are always potential.
        </p>
        {causes.length === 0 ? (
          <EmptyState
            title="No confirmed root causes"
            description="Check-level findings did not match a deterministic root-cause rule."
          />
        ) : (
          <div className="cause-grid">
            {causes.map((cause, index) => (
              <article key={text(cause.id) || index} className="cause-card">
                <div className="row-title">
                  <strong>{text(cause.title) || "Root cause"}</strong>
                  <Badge tone={severityTone(text(cause.severity))}>
                    {text(cause.severity) || "info"}
                  </Badge>
                </div>
                <p>{text(cause.summary)}</p>
                <div className="cause-meta">
                  <Badge tone={text(cause.status) === "confirmed" ? "good" : "warn"}>
                    {text(cause.status) === "confirmed" ? "confirmed" : "potential"}
                  </Badge>
                  <span>Confidence {Math.round(Number(cause.confidence ?? 0) * 100)}%</span>
                  <span>{text(cause.category)}</span>
                </div>
                {Array.isArray(cause.evidence) && cause.evidence.length > 0 ? (
                  <details className="evidence-details">
                    <summary>Evidence ({cause.evidence.length})</summary>
                    <pre>{JSON.stringify(cause.evidence, null, 2)}</pre>
                  </details>
                ) : null}
                {Array.isArray(cause.recommendations) && cause.recommendations.length > 0 ? (
                  <ul className="recommendation-bullets">
                    {cause.recommendations
                      .filter((item): item is string => typeof item === "string")
                      .map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                  </ul>
                ) : null}
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

function ChecksTab({ checks }: { checks: DiagnosticRunDetail["checks"] }) {
  const grouped = useMemo(() => {
    const groups = new Map<string, typeof checks>();
    for (const check of checks) {
      groups.set(check.category, [...(groups.get(check.category) ?? []), check]);
    }
    return [...groups.entries()];
  }, [checks]);

  if (checks.length === 0) {
    return <EmptyState title="No checks recorded" description="The run may have failed early." />;
  }
  return (
    <div className="stack">
      {grouped.map(([category, items]) => (
        <section key={category}>
          <h3 className="section-title">{titleCase(category)}</h3>
          <div className="check-list">
            {items.map((check) => (
              <details key={check.check_key} className="check-row">
                <summary>
                  <StatusBadge status={check.status} />
                  <span className="check-title">{check.title}</span>
                  <span className="check-score">
                    {check.score} / {check.weight}
                  </span>
                  <span className="muted">{formatDuration(check.duration_ms)}</span>
                </summary>
                <div className="check-body">
                  <p>{check.summary ?? "No summary."}</p>
                  <pre>{JSON.stringify(check.details, null, 2)}</pre>
                </div>
              </details>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

function FindingsTab({ findings }: { findings: DiagnosticRunDetail["findings"] }) {
  if (findings.length === 0) {
    return (
      <EmptyState
        title="No findings"
        description="All checks passed or returned informational results only."
      />
    );
  }
  return (
    <div className="finding-list">
      {findings.map((finding) => (
        <article key={finding.id} className={`finding-card finding-${severityTone(finding.severity)}`}>
          <div className="row-title">
            <h3>{finding.title}</h3>
            <Badge tone={severityTone(finding.severity)}>{finding.severity}</Badge>
          </div>
          <p>{finding.description}</p>
          {finding.recommendation ? (
            <div className="finding-recommendation">
              <CheckIcon width={15} height={15} />
              <span>{finding.recommendation}</span>
            </div>
          ) : null}
          {Object.keys(finding.evidence).length > 0 ? (
            <details className="evidence-details">
              <summary>Evidence</summary>
              <pre>{JSON.stringify(finding.evidence, null, 2)}</pre>
            </details>
          ) : null}
          <div className="finding-meta">
            <span>{titleCase(finding.category)}</span>
            {finding.check_key ? <span>{finding.check_key}</span> : null}
          </div>
        </article>
      ))}
    </div>
  );
}

function AiTab({ detail }: { detail: DiagnosticRunDetail }) {
  const analysis = detail.ai_analysis;
  if (!analysis) {
    return (
      <EmptyState
        title="No AI analysis stored"
        description="The deterministic report is still available in the overview and findings tabs."
      />
    );
  }
  const causes = arrayOfDict(analysis.root_causes);
  const recommendations = arrayOfDict(analysis.recommendations);
  return (
    <div className="stack">
      <div className="ai-meta">
        <Badge tone={statusTone(analysis.status)}>{analysis.status}</Badge>
        <span>{analysis.provider_name ?? "No provider"}</span>
        <span>{analysis.model ?? "No model"}</span>
        <span>{formatNumber(analysis.latency_ms)} ms</span>
        <span>
          {formatNumber(analysis.input_tokens)} in / {formatNumber(analysis.output_tokens)} out
        </span>
      </div>
      {analysis.error ? <Notice tone="error">{analysis.error}</Notice> : null}
      <p className="ai-summary">
        {analysis.summary ??
          "No LLM summary is available. Deterministic analysis remains authoritative."}
      </p>
      {causes.length > 0 ? (
        <section>
          <h3 className="section-title">AI root causes</h3>
          <p className="muted">
            Causes produced by the language model are always labeled potential. If the model
            returned no causes, the deterministic list is shown with its own confirmed/potential
            labels.
          </p>
          <div className="cause-grid">
            {causes.map((cause, index) => (
              <article key={index} className="cause-card">
                <div className="row-title">
                  <strong>{text(cause.title)}</strong>
                  <Badge tone={text(cause.status) === "confirmed" ? "good" : "warn"}>
                    {text(cause.status) === "confirmed" ? "confirmed" : "potential"}
                  </Badge>
                  <Badge tone="info">
                    {Math.round(Number(cause.confidence ?? 0) * 100)}%
                  </Badge>
                </div>
                <p>{text(cause.explanation)}</p>
                {Array.isArray(cause.affected_checks) ? (
                  <div className="chip-row">
                    {cause.affected_checks
                      .filter((item): item is string => typeof item === "string")
                      .map((item) => (
                        <span key={item} className="chip">
                          {item}
                        </span>
                      ))}
                  </div>
                ) : null}
              </article>
            ))}
          </div>
        </section>
      ) : null}
      {recommendations.length > 0 ? (
        <section>
          <h3 className="section-title">AI recommendations</h3>
          <div className="finding-list">
            {recommendations.map((recommendation, index) => (
              <article key={index} className="finding-card">
                <div className="row-title">
                  <h3>{text(recommendation.title)}</h3>
                  <Badge
                    tone={
                      text(recommendation.priority) === "high"
                        ? "bad"
                        : text(recommendation.priority) === "medium"
                          ? "warn"
                          : "muted"
                    }
                  >
                    {text(recommendation.priority) || "low"}
                  </Badge>
                </div>
                <p>{text(recommendation.detail)}</p>
                <div className="finding-meta">
                  <span>Effort: {text(recommendation.effort) || "unknown"}</span>
                  {recommendation.related_check ? (
                    <span>Check: {text(recommendation.related_check)}</span>
                  ) : null}
                </div>
              </article>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
