import { useMemo, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { Recommendation } from "../api/types";
import { useAuth } from "../auth/AuthProvider";
import {
  AlertIcon,
  CheckIcon,
  RecommendationIcon,
  RefreshIcon,
  SearchIcon,
} from "../components/Icons";
import {
  Badge,
  EmptyState,
  ErrorNotice,
  Loading,
  Notice,
  PageHeader,
  StatCard,
  StatusBadge,
} from "../components/ui";
import { useQuery } from "../hooks/useQuery";
import { shortId, timeAgo, titleCase } from "../utils/format";

type WorkflowStatus = "open" | "acknowledged" | "done" | "dismissed";
type StatusFilter = WorkflowStatus | "all";

const WORKFLOW_STATUSES: WorkflowStatus[] = [
  "open",
  "acknowledged",
  "done",
  "dismissed",
];

const PRIORITY_RANK: Record<string, number> = { high: 0, medium: 1, low: 2 };

function priorityTone(priority: string): string {
  if (priority === "high" || priority === "critical") return "bad";
  if (priority === "medium") return "warn";
  return "muted";
}

function sourceTone(source: string): string {
  if (source === "ai") return "brand";
  if (source === "rules") return "info";
  return "muted";
}

export default function RecommendationsPage() {
  const { orgId, canWrite } = useAuth();
  const recommendationsQuery = useQuery<Recommendation[]>(
    orgId ? `/orgs/${orgId}/recommendations?limit=200` : null
  );
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("open");
  const [priorityFilter, setPriorityFilter] = useState("all");
  const [categoryFilter, setCategoryFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const recommendations = recommendationsQuery.data ?? [];

  const counts = useMemo(() => {
    const base: Record<WorkflowStatus, number> = {
      open: 0,
      acknowledged: 0,
      done: 0,
      dismissed: 0,
    };
    for (const recommendation of recommendations) {
      if (recommendation.status in base) {
        base[recommendation.status as WorkflowStatus] += 1;
      }
    }
    return base;
  }, [recommendations]);

  const categories = useMemo(
    () => [...new Set(recommendations.map((item) => item.category))].sort(),
    [recommendations]
  );

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return recommendations
      .filter((recommendation) => {
        if (statusFilter !== "all" && recommendation.status !== statusFilter) {
          return false;
        }
        if (priorityFilter !== "all" && recommendation.priority !== priorityFilter) {
          return false;
        }
        if (categoryFilter !== "all" && recommendation.category !== categoryFilter) {
          return false;
        }
        if (!needle) {
          return true;
        }
        return (
          recommendation.title.toLowerCase().includes(needle) ||
          recommendation.detail.toLowerCase().includes(needle) ||
          recommendation.category.toLowerCase().includes(needle) ||
          recommendation.source.toLowerCase().includes(needle)
        );
      })
      .sort((a, b) => {
        const priorityDelta =
          (PRIORITY_RANK[a.priority] ?? 9) - (PRIORITY_RANK[b.priority] ?? 9);
        if (priorityDelta !== 0) {
          return priorityDelta;
        }
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
  }, [recommendations, statusFilter, priorityFilter, categoryFilter, search]);

  const updateStatus = async (recommendation: Recommendation, status: WorkflowStatus) => {
    if (!orgId) return;
    setBusy(`${recommendation.id}-${status}`);
    setActionError(null);
    setMessage(null);
    try {
      const updated = await api.patch<Recommendation>(
        `/orgs/${orgId}/recommendations/${recommendation.id}`,
        { status }
      );
      recommendationsQuery.setData(
        recommendations.map((item) => (item.id === updated.id ? updated : item))
      );
      setMessage(`“${updated.title}” moved to ${titleCase(updated.status)}.`);
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const error = recommendationsQuery.error;

  return (
    <div className="page">
      <PageHeader
        eyebrow="Remediation workflow"
        title="Recommendations"
        subtitle="Evidence-linked actions produced by every diagnostic, with a durable review lifecycle."
        actions={
          <button
            type="button"
            className="button button-secondary"
            onClick={() => recommendationsQuery.refresh()}
          >
            <RefreshIcon width={16} height={16} />
            Refresh
          </button>
        }
      />

      {error ? (
        <ErrorNotice message={error} onRetry={recommendationsQuery.refresh} />
      ) : null}
      {actionError ? <ErrorNotice message={actionError} /> : null}
      {message ? <Notice tone="success">{message}</Notice> : null}

      <section className="stat-grid stat-grid-4">
        <StatCard
          label="Open"
          value={counts.open}
          detail="Waiting for an operator decision"
          tone={counts.open ? "warn" : "good"}
          icon={<AlertIcon width={18} height={18} />}
        />
        <StatCard
          label="Acknowledged"
          value={counts.acknowledged}
          detail="Accepted, remediation in progress"
          tone="info"
          icon={<RecommendationIcon width={18} height={18} />}
        />
        <StatCard
          label="Resolved"
          value={counts.done}
          detail="Closed after remediation"
          tone="good"
          icon={<CheckIcon width={18} height={18} />}
        />
        <StatCard
          label="Dismissed"
          value={counts.dismissed}
          detail="Accepted risk or false positive"
          tone="muted"
          icon={<RecommendationIcon width={18} height={18} />}
        />
      </section>

      <section className="panel">
        <div className="panel-header">
          <div>
            <h2>Review queue</h2>
            <p>
              Only writers can change status. Every transition is recorded in the organization
              audit trail.
            </p>
          </div>
          <div className="segment" role="group" aria-label="Filter by workflow status">
            <button
              type="button"
              className={statusFilter === "all" ? "active" : ""}
              onClick={() => setStatusFilter("all")}
            >
              All
            </button>
            {WORKFLOW_STATUSES.map((status) => (
              <button
                key={status}
                type="button"
                className={statusFilter === status ? "active" : ""}
                onClick={() => setStatusFilter(status)}
              >
                {titleCase(status)}
              </button>
            ))}
          </div>
        </div>

        <div className="toolbar">
          <div className="toolbar-group">
            <label className="select-field">
              <span className="sr-only">Filter by priority</span>
              <select
                value={priorityFilter}
                onChange={(event) => setPriorityFilter(event.target.value)}
              >
                <option value="all">All priorities</option>
                <option value="high">High</option>
                <option value="medium">Medium</option>
                <option value="low">Low</option>
              </select>
            </label>
            <label className="select-field">
              <span className="sr-only">Filter by category</span>
              <select
                value={categoryFilter}
                onChange={(event) => setCategoryFilter(event.target.value)}
              >
                <option value="all">All categories</option>
                {categories.map((category) => (
                  <option key={category} value={category}>
                    {titleCase(category)}
                  </option>
                ))}
              </select>
            </label>
            <label className="search-field">
              <SearchIcon width={16} height={16} />
              <input
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search title, detail, or category"
                aria-label="Search recommendations"
              />
            </label>
          </div>
          <span className="muted">
            {filtered.length} of {recommendations.length} recommendations
          </span>
        </div>

        {recommendationsQuery.loading && recommendations.length === 0 ? (
          <Loading label="Loading recommendations…" />
        ) : recommendations.length === 0 ? (
          <EmptyState
            icon={<RecommendationIcon width={24} height={24} />}
            title="No recommendations yet"
            description="Run a diagnostic against an authorized target. Findings are converted into an actionable remediation plan."
          />
        ) : filtered.length === 0 ? (
          <EmptyState
            icon={<SearchIcon width={22} height={22} />}
            title="No recommendations match"
            description="Change the status, priority, category, or search filters."
          />
        ) : (
          <div className="recommendation-board">
            {filtered.map((recommendation) => {
              const isBusy = busy?.startsWith(recommendation.id) ?? false;
              return (
                <article
                  key={recommendation.id}
                  className={`recommendation-item recommendation-${priorityTone(
                    recommendation.priority
                  )}`}
                >
                  <div className="recommendation-item-top">
                    <div className="chip-row">
                      <Badge tone={priorityTone(recommendation.priority)}>
                        {recommendation.priority}
                      </Badge>
                      <StatusBadge status={recommendation.status} />
                      <Badge tone={sourceTone(recommendation.source)}>
                        {recommendation.source}
                      </Badge>
                      <Badge tone="muted">{titleCase(recommendation.category)}</Badge>
                    </div>
                    <span className="muted">{timeAgo(recommendation.created_at)}</span>
                  </div>

                  <h3 className="recommendation-title">{recommendation.title}</h3>
                  <p className="recommendation-detail">{recommendation.detail}</p>

                  <div className="recommendation-item-bottom">
                    <span className="muted">
                      {recommendation.run_id
                        ? `From run ${shortId(recommendation.run_id)}`
                        : "Manual entry"}
                    </span>
                    <div className="table-actions">
                      {canWrite ? (
                        <>
                          {recommendation.status === "open" ? (
                            <button
                              type="button"
                              className="button button-secondary button-small"
                              disabled={isBusy}
                              onClick={() => updateStatus(recommendation, "acknowledged")}
                            >
                              Acknowledge
                            </button>
                          ) : null}
                          {recommendation.status !== "done" ? (
                            <button
                              type="button"
                              className="button button-primary button-small"
                              disabled={isBusy}
                              onClick={() => updateStatus(recommendation, "done")}
                            >
                              Mark done
                            </button>
                          ) : null}
                          {recommendation.status !== "dismissed" ? (
                            <button
                              type="button"
                              className="button button-ghost button-small"
                              disabled={isBusy}
                              onClick={() => updateStatus(recommendation, "dismissed")}
                            >
                              Dismiss
                            </button>
                          ) : null}
                          {recommendation.status !== "open" ? (
                            <button
                              type="button"
                              className="button button-ghost button-small"
                              disabled={isBusy}
                              onClick={() => updateStatus(recommendation, "open")}
                            >
                              Reopen
                            </button>
                          ) : null}
                        </>
                      ) : (
                        <span className="muted">Read-only role</span>
                      )}
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
