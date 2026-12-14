import { Link } from "react-router-dom";

import { useAuth } from "../auth/AuthProvider";
import {
  AgentIcon,
  AlertIcon,
  DashboardIcon,
  LlmIcon,
  MonitorIcon,
  PlusIcon,
  RefreshIcon,
  TargetIcon,
} from "../components/Icons";
import {
  Badge,
  ErrorNotice,
  EmptyState,
  Loading,
  PageHeader,
  ScoreRing,
  Sparkline,
  StatCard,
  StatusBadge,
} from "../components/ui";
import { useQuery } from "../hooks/useQuery";
import type {
  Agent,
  Incident,
  LlmAnalytics,
  Monitor,
  Recommendation,
  Target,
} from "../api/types";
import {
  formatCurrency,
  formatNumber,
  formatPercent,
  timeAgo,
} from "../utils/format";

export default function DashboardPage() {
  const { orgId, user, org } = useAuth();
  const targetsQuery = useQuery<Target[]>(orgId ? `/orgs/${orgId}/targets` : null);
  const monitorsQuery = useQuery<Monitor[]>(orgId ? `/orgs/${orgId}/monitors` : null);
  const incidentsQuery = useQuery<Incident[]>(
    orgId ? `/orgs/${orgId}/incidents?status=open&limit=100` : null
  );
  const agentsQuery = useQuery<Agent[]>(orgId ? `/orgs/${orgId}/agents` : null);
  const analyticsQuery = useQuery<LlmAnalytics>(
    orgId ? `/orgs/${orgId}/llm/analytics?window_hours=24` : null
  );
  const recommendationsQuery = useQuery<Recommendation[]>(
    orgId ? `/orgs/${orgId}/recommendations?status=open&limit=8` : null
  );

  const targets = targetsQuery.data ?? [];
  const monitors = monitorsQuery.data ?? [];
  const incidents = incidentsQuery.data ?? [];
  const agents = agentsQuery.data ?? [];
  const analytics = analyticsQuery.data;
  const recommendations = recommendationsQuery.data ?? [];

  const scoredTargets = targets.filter((target) => target.last_score !== null);
  const averageScore = scoredTargets.length
    ? Math.round(
        scoredTargets.reduce((sum, target) => sum + (target.last_score ?? 0), 0) /
          scoredTargets.length
      )
    : null;
  const activeAgents = agents.filter((agent) => agent.status === "active").length;
  const attentionMonitors = monitors
    .filter((monitor) => ["down", "degraded"].includes(monitor.status))
    .sort((a, b) => (a.status === "down" ? -1 : 1) - (b.status === "down" ? -1 : 1));
  const weakestTargets = [...targets]
    .sort((a, b) => (a.last_score ?? 101) - (b.last_score ?? 101))
    .slice(0, 6);

  const loading =
    targetsQuery.loading ||
    monitorsQuery.loading ||
    incidentsQuery.loading ||
    agentsQuery.loading ||
    analyticsQuery.loading;
  const error =
    targetsQuery.error ||
    monitorsQuery.error ||
    incidentsQuery.error ||
    agentsQuery.error ||
    analyticsQuery.error;
  const refreshAll = () => {
    targetsQuery.refresh();
    monitorsQuery.refresh();
    incidentsQuery.refresh();
    agentsQuery.refresh();
    analyticsQuery.refresh();
    recommendationsQuery.refresh();
  };
  const firstName = user?.full_name.split(/\s+/)[0] ?? "operator";

  return (
    <div className="page">
      <PageHeader
        eyebrow="Operations overview"
        title={`Welcome back, ${firstName}`}
        subtitle={
          org
            ? `Live operational state for ${org.org_name}, scoped to your ${org.role} role.`
            : "Live operational state for your workspace."
        }
        actions={
          <>
            <button type="button" className="button button-secondary" onClick={refreshAll}>
              <RefreshIcon width={16} height={16} />
              Refresh
            </button>
            <Link to="/targets" className="button button-primary">
              <PlusIcon width={16} height={16} />
              Add target
            </Link>
          </>
        }
      />

      {error ? <ErrorNotice message={error} onRetry={refreshAll} /> : null}
      {loading && targets.length === 0 ? (
        <Loading label="Loading workspace telemetry…" />
      ) : (
        <>
          <section className="stat-grid" aria-label="Workspace summary">
            <StatCard
              label="Fleet score"
              value={<ScoreRing score={averageScore} size={58} />}
              detail={
                scoredTargets.length
                  ? `Average of ${scoredTargets.length} completed diagnostic${scoredTargets.length === 1 ? "" : "s"}`
                  : "Run a diagnostic to establish a baseline"
              }
              tone="brand"
              icon={<DashboardIcon width={18} height={18} />}
            />
            <StatCard
              label="Targets"
              value={formatNumber(targets.length)}
              detail={`${targets.filter((target) => !target.authorized).length} awaiting authorization`}
              tone="info"
              icon={<TargetIcon width={18} height={18} />}
            />
            <StatCard
              label="Open incidents"
              value={formatNumber(incidents.length)}
              detail={
                incidents.length
                  ? `Most recent ${timeAgo(incidents[0].opened_at)}`
                  : "No unresolved incidents"
              }
              tone={incidents.length ? "bad" : "good"}
              icon={<AlertIcon width={18} height={18} />}
            />
            <StatCard
              label="Active agents"
              value={`${formatNumber(activeAgents)} / ${formatNumber(agents.length)}`}
              detail={`${agents.filter((agent) => agent.status === "stale").length} stale · push-only reporting`}
              tone="good"
              icon={<AgentIcon width={18} height={18} />}
            />
            <StatCard
              label="LLM error rate · 24h"
              value={analytics ? formatPercent(analytics.error_rate, 2) : "—"}
              detail={
                analytics
                  ? `${formatNumber(analytics.requests)} requests · p95 ${formatNumber(analytics.p95_latency_ms)} ms`
                  : "No provider telemetry yet"
              }
              tone={analytics && analytics.error_rate > 0.05 ? "warn" : "info"}
              icon={<LlmIcon width={18} height={18} />}
            />
          </section>

          <div className="dashboard-columns">
            <div className="stack">
              <section className="panel">
                <div className="panel-header">
                  <div>
                    <h2>Attention needed</h2>
                    <p>Open incidents and monitored targets outside their budget.</p>
                  </div>
                  <Link to="/monitors" className="text-link">
                    View monitors
                  </Link>
                </div>
                {attentionMonitors.length === 0 ? (
                  <EmptyState
                    icon={<MonitorIcon width={22} height={22} />}
                    title="Monitors are inside budget"
                    description="No monitored target is currently down or degraded."
                    action={
                      <Link to="/monitors" className="button button-secondary button-small">
                        Configure monitoring
                      </Link>
                    }
                  />
                ) : (
                  <ul className="attention-list">
                    {attentionMonitors.map((monitor) => {
                      const target = targets.find((item) => item.id === monitor.target_id);
                      return (
                        <li key={monitor.id}>
                          <div className="attention-icon">
                            <AlertIcon width={18} height={18} />
                          </div>
                          <div className="grow">
                            <div className="row-title">
                              <strong>{monitor.name}</strong>
                              <StatusBadge status={monitor.status} />
                            </div>
                            <span className="muted">
                              {target?.host ?? "unknown target"} ·{" "}
                              {monitor.last_error ??
                                `${monitor.consecutive_failures} failed check(s) · HTTP ${
                                  monitor.last_status_code ?? "—"
                                }`}
                            </span>
                          </div>
                          {target ? (
                            <Link
                              to={`/targets/${target.id}`}
                              className="button button-ghost button-small"
                            >
                              Inspect
                            </Link>
                          ) : null}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              <section className="panel">
                <div className="panel-header">
                  <div>
                    <h2>Fleet health</h2>
                    <p>Latest diagnostic score and monitoring state per target.</p>
                  </div>
                  <Link to="/targets" className="text-link">
                    All targets
                  </Link>
                </div>
                {targets.length === 0 ? (
                  <EmptyState
                    icon={<TargetIcon width={22} height={22} />}
                    title="No targets yet"
                    description="Add an authorized website target to run your first diagnostic."
                    action={
                      <Link to="/targets" className="button button-primary button-small">
                        Add a target
                      </Link>
                    }
                  />
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Target</th>
                          <th>Score</th>
                          <th>Monitor</th>
                          <th>Last run</th>
                        </tr>
                      </thead>
                      <tbody>
                        {weakestTargets.map((target) => (
                          <tr key={target.id}>
                            <td>
                              <Link to={`/targets/${target.id}`} className="table-link">
                                <strong>{target.name}</strong>
                                <span>{target.host}</span>
                              </Link>
                            </td>
                            <td>
                              {target.last_score === null ? (
                                <Badge tone="muted">No run</Badge>
                              ) : (
                                <div className="score-inline">
                                  <span className="score-number">{target.last_score}</span>
                                  <Badge
                                    tone={
                                      target.last_score >= 85
                                        ? "good"
                                        : target.last_score >= 65
                                          ? "warn"
                                          : "bad"
                                    }
                                  >
                                    {target.last_score >= 85
                                      ? "healthy"
                                      : target.last_score >= 65
                                        ? "watch"
                                        : "at risk"}
                                  </Badge>
                                </div>
                              )}
                            </td>
                            <td>
                              {target.monitor_status ? (
                                <StatusBadge status={target.monitor_status} />
                              ) : (
                                <span className="muted">Not monitored</span>
                              )}
                            </td>
                            <td>
                              <span className="muted">{timeAgo(target.last_run_at)}</span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </div>

            <div className="stack">
              <section className="panel">
                <div className="panel-header">
                  <div>
                    <h2>LLM telemetry · 24h</h2>
                    <p>Provider traffic captured from diagnostics and agent ingest.</p>
                  </div>
                  <Link to="/llm" className="text-link">
                    Open
                  </Link>
                </div>
                {analytics && analytics.requests > 0 ? (
                  <>
                    <div className="metric-row">
                      <div>
                        <span className="metric-label">Requests</span>
                        <strong>{formatNumber(analytics.requests)}</strong>
                      </div>
                      <div>
                        <span className="metric-label">Errors</span>
                        <strong>{formatNumber(analytics.errors)}</strong>
                      </div>
                      <div>
                        <span className="metric-label">Cost</span>
                        <strong>{formatCurrency(analytics.cost_usd)}</strong>
                      </div>
                    </div>
                    <div className="chart-caption">
                      <span>Requests by hour</span>
                      <span>{formatNumber(analytics.total_tokens)} tokens</span>
                    </div>
                    <Sparkline
                      values={analytics.buckets.map((bucket) => bucket.requests)}
                      tone={analytics.errors > 0 ? "warn" : "good"}
                      ariaLabel="LLM requests by hour"
                    />
                  </>
                ) : (
                  <EmptyState
                    icon={<LlmIcon width={22} height={22} />}
                    title="No LLM traffic recorded"
                    description="Add an OpenAI-compatible provider or send telemetry from your own applications."
                    action={
                      <Link to="/llm" className="button button-secondary button-small">
                        Configure LLM observability
                      </Link>
                    }
                  />
                )}
              </section>

              <section className="panel">
                <div className="panel-header">
                  <div>
                    <h2>Open recommendations</h2>
                    <p>Prioritized remediation from the latest analysis.</p>
                  </div>
                  <Link to="/recommendations" className="text-link">
                    Workflow
                  </Link>
                </div>
                {recommendations.length === 0 ? (
                  <EmptyState
                    title="Nothing open"
                    description="Recommendations appear after diagnostics produce findings."
                  />
                ) : (
                  <ul className="recommendation-list">
                    {recommendations.slice(0, 5).map((recommendation) => (
                      <li key={recommendation.id}>
                        <div className="row-title">
                          <strong>{recommendation.title}</strong>
                          <Badge
                            tone={
                              recommendation.priority === "high"
                                ? "bad"
                                : recommendation.priority === "medium"
                                  ? "warn"
                                  : "muted"
                            }
                          >
                            {recommendation.priority}
                          </Badge>
                        </div>
                        <p>{recommendation.detail}</p>
                        <span className="muted">
                          {recommendation.source} · {timeAgo(recommendation.created_at)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
