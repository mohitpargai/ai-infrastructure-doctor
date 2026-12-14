import { useEffect, useMemo, useState, type FormEvent } from "react";

import { api, errorMessage } from "../api/client";
import type { Agent, Project, ProvisionedAgent, ServerSample } from "../api/types";
import { useAuth } from "../auth/AuthProvider";
import {
  AgentIcon,
  CopyIcon,
  PlusIcon,
  RefreshIcon,
  ServerIcon,
} from "../components/Icons";
import {
  Badge,
  CopyButton,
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
import { formatDate, formatNumber, formatPercent, timeAgo } from "../utils/format";

function formatUptime(seconds: number | null): string {
  if (seconds === null) return "—";
  const days = Math.floor(seconds / 86_400);
  const hours = Math.floor((seconds % 86_400) / 3_600);
  if (days > 0) return `${days}d ${hours}h`;
  const minutes = Math.floor((seconds % 3_600) / 60);
  return `${hours}h ${minutes}m`;
}

export default function AgentsPage() {
  const { orgId, canWrite, canAdmin } = useAuth();
  const projectsQuery = useQuery<Project[]>(orgId ? `/orgs/${orgId}/projects` : null);
  const agentsQuery = useQuery<Agent[]>(
    orgId ? `/orgs/${orgId}/agents` : null,
    { pollMs: 15000 }
  );
  const [projectFilter, setProjectFilter] = useState("all");
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null);
  const samplesQuery = useQuery<ServerSample[]>(
    orgId && selectedAgentId
      ? `/orgs/${orgId}/agents/${selectedAgentId}/samples?limit=60`
      : null,
    { pollMs: selectedAgentId ? 10000 : 0 }
  );
  const [createOpen, setCreateOpen] = useState(false);
  const [provisioned, setProvisioned] = useState<ProvisionedAgent | null>(null);
  const [form, setForm] = useState({
    project_id: "",
    name: "",
    report_interval_seconds: 30,
  });
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const projects = projectsQuery.data ?? [];
  const allAgents = agentsQuery.data ?? [];
  const agents = useMemo(
    () =>
      projectFilter === "all"
        ? allAgents
        : allAgents.filter((agent) => agent.project_id === projectFilter),
    [allAgents, projectFilter]
  );
  const selectedAgent = allAgents.find((agent) => agent.id === selectedAgentId) ?? null;
  const samples = samplesQuery.data ?? [];
  const chronological = [...samples].reverse();
  const latestSample = samples[0] ?? null;
  const projectName = (projectId: string) =>
    projects.find((project) => project.id === projectId)?.name ?? "Unknown project";

  const active = allAgents.filter((agent) => agent.status === "active").length;
  const stale = allAgents.filter((agent) => agent.status === "stale").length;
  const reported = allAgents.filter((agent) => agent.last_seen_at !== null).length;

  useEffect(() => {
    if (agents.length > 0 && (!selectedAgentId || !agents.some((a) => a.id === selectedAgentId))) {
      setSelectedAgentId(agents[0].id);
    }
  }, [agents, selectedAgentId]);

  const refresh = () => {
    projectsQuery.refresh();
    agentsQuery.refresh();
    samplesQuery.refresh();
  };

  const openCreate = () => {
    setFormError(null);
    setProvisioned(null);
    setForm((current) => ({
      ...current,
      project_id: current.project_id || projects[0]?.id || "",
    }));
    setCreateOpen(true);
  };

  const closeModal = () => {
    setCreateOpen(false);
    setProvisioned(null);
    setFormError(null);
  };

  const createAgent = async (event: FormEvent) => {
    event.preventDefault();
    if (!orgId) return;
    setFormError(null);
    setBusy("create");
    try {
      const agent = await api.post<ProvisionedAgent>(
        `/orgs/${orgId}/projects/${form.project_id}/agents`,
        {
          name: form.name.trim(),
          report_interval_seconds: form.report_interval_seconds,
        }
      );
      setProvisioned(agent);
      agentsQuery.refresh();
      setSelectedAgentId(agent.id);
    } catch (exc) {
      setFormError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const revokeAgent = async (agent: Agent) => {
    if (!orgId) return;
    if (!window.confirm(`Revoke “${agent.name}”? Its bearer token stops working immediately.`)) {
      return;
    }
    setBusy(`revoke-${agent.id}`);
    setActionError(null);
    try {
      await api.post(`/orgs/${orgId}/agents/${agent.id}/revoke`);
      setMessage("Agent revoked. Ingest requests with its token will be rejected.");
      agentsQuery.refresh();
    } catch (exc) {
      setActionError(errorMessage(exc));
    } finally {
      setBusy(null);
    }
  };

  const loading = projectsQuery.loading || agentsQuery.loading;
  const error = projectsQuery.error || agentsQuery.error;

  return (
    <div className="page">
      <PageHeader
        eyebrow="Server telemetry"
        title="Agents"
        subtitle="Push-only metrics collection. Agents never expose an inbound port and can be revoked instantly."
        actions={
          <>
            <button type="button" className="button button-secondary" onClick={refresh}>
              <RefreshIcon width={16} height={16} />
              Refresh
            </button>
            {canWrite ? (
              <button type="button" className="button button-primary" onClick={openCreate}>
                <PlusIcon width={16} height={16} />
                Create agent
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
          label="Agents"
          value={formatNumber(allAgents.length)}
          detail={`${reported} reporting`}
          tone="info"
          icon={<AgentIcon width={18} height={18} />}
        />
        <StatCard
          label="Active"
          value={formatNumber(active)}
          detail="Within three report intervals"
          tone="good"
          icon={<ServerIcon width={18} height={18} />}
        />
        <StatCard
          label="Stale"
          value={formatNumber(stale)}
          detail="Token valid, no recent sample"
          tone={stale ? "warn" : "muted"}
          icon={<AgentIcon width={18} height={18} />}
        />
        <StatCard
          label="Latest sample"
          value={latestSample ? timeAgo(latestSample.collected_at) : "—"}
          detail={latestSample ? `CPU ${formatPercent(latestSample.cpu_percent / 100, 1)}` : "Select an agent"}
          tone="brand"
          icon={<ServerIcon width={18} height={18} />}
        />
      </section>

      {loading && allAgents.length === 0 ? (
        <Loading label="Loading agents…" />
      ) : allAgents.length === 0 ? (
        <EmptyState
          icon={<AgentIcon width={24} height={24} />}
          title="No agents registered"
          description="Create an agent token, then run the push-only psutil agent on a server you own."
          action={
            canWrite ? (
              <button
                type="button"
                className="button button-primary button-small"
                onClick={openCreate}
                disabled={projects.length === 0}
              >
                Create agent
              </button>
            ) : undefined
          }
        />
      ) : (
        <div className="content-two-column">
          <section className="panel">
            <div className="toolbar">
              <label className="select-field">
                <span className="sr-only">Filter by project</span>
                <select
                  value={projectFilter}
                  onChange={(event) => setProjectFilter(event.target.value)}
                >
                  <option value="all">All projects</option>
                  {projects.map((project) => (
                    <option key={project.id} value={project.id}>
                      {project.name}
                    </option>
                  ))}
                </select>
              </label>
              <span className="muted">
                {agents.length} of {allAgents.length} agents
              </span>
            </div>
            <div className="agent-list">
              {agents.map((agent) => (
                <button
                  key={agent.id}
                  type="button"
                  className={`agent-card ${agent.id === selectedAgentId ? "active" : ""}`}
                  onClick={() => setSelectedAgentId(agent.id)}
                >
                  <div className="agent-card-top">
                    <span className={`agent-glyph glyph-${agent.status}`}>
                      <ServerIcon width={20} height={20} />
                    </span>
                    <div className="grow">
                      <div className="row-title">
                        <strong>{agent.name}</strong>
                        <StatusBadge status={agent.status} />
                      </div>
                      <span className="muted">
                        {agent.hostname ?? "No hostname yet"} · {projectName(agent.project_id)}
                      </span>
                    </div>
                  </div>
                  <div className="agent-card-meta">
                    <span>Seen {timeAgo(agent.last_seen_at)}</span>
                    <span>{agent.report_interval_seconds}s interval</span>
                    <span>{agent.agent_version ?? "unknown version"}</span>
                  </div>
                </button>
              ))}
            </div>
          </section>

          <aside className="stack">
            {selectedAgent ? (
              <>
                <section className="panel">
                  <div className="panel-header">
                    <div>
                      <h2>{selectedAgent.name}</h2>
                      <p>
                        Token prefix <code>{selectedAgent.token_prefix}…</code> · created{" "}
                        {formatDate(selectedAgent.created_at)}
                      </p>
                    </div>
                    <StatusBadge status={selectedAgent.status} />
                  </div>
                  <div className="metric-row">
                    <div>
                      <span className="metric-label">CPU</span>
                      <strong>
                        {latestSample ? formatPercent(latestSample.cpu_percent / 100, 1) : "—"}
                      </strong>
                    </div>
                    <div>
                      <span className="metric-label">Memory</span>
                      <strong>
                        {latestSample
                          ? formatPercent(latestSample.memory_percent / 100, 1)
                          : "—"}
                      </strong>
                    </div>
                    <div>
                      <span className="metric-label">Disk</span>
                      <strong>
                        {latestSample
                          ? formatPercent(latestSample.disk_percent / 100, 1)
                          : "—"}
                      </strong>
                    </div>
                  </div>
                  <div className="agent-detail-grid">
                    <div>
                      <span>Platform</span>
                      <strong>{selectedAgent.platform ?? "—"}</strong>
                    </div>
                    <div>
                      <span>Last seen</span>
                      <strong>{timeAgo(selectedAgent.last_seen_at)}</strong>
                    </div>
                    <div>
                      <span>Uptime</span>
                      <strong>{formatUptime(latestSample?.uptime_seconds ?? null)}</strong>
                    </div>
                    <div>
                      <span>Processes</span>
                      <strong>{formatNumber(latestSample?.process_count ?? null)}</strong>
                    </div>
                  </div>
                  {latestSample ? (
                    <div className="chip-row">
                      <Badge tone="muted">{latestSample.hostname}</Badge>
                      <Badge tone="muted">
                        load {latestSample.load_1 ?? "—"} / {latestSample.load_5 ?? "—"} /{" "}
                        {latestSample.load_15 ?? "—"}
                      </Badge>
                      <Badge tone="muted">
                        collected {timeAgo(latestSample.collected_at)}
                      </Badge>
                    </div>
                  ) : null}
                  {canAdmin && !selectedAgent.revoked_at ? (
                    <button
                      type="button"
                      className="button button-danger-ghost button-small"
                      onClick={() => revokeAgent(selectedAgent)}
                      disabled={busy === `revoke-${selectedAgent.id}`}
                    >
                      Revoke agent
                    </button>
                  ) : null}
                </section>

                <section className="panel">
                  <div className="panel-header">
                    <div>
                      <h2>Metric history</h2>
                      <p>Latest {samples.length} samples from this agent.</p>
                    </div>
                  </div>
                  {samplesQuery.loading && samples.length === 0 ? (
                    <Loading label="Loading samples…" />
                  ) : samplesQuery.error ? (
                    <ErrorNotice message={samplesQuery.error} onRetry={samplesQuery.refresh} />
                  ) : samples.length === 0 ? (
                    <EmptyState
                      title="No samples yet"
                      description="Start the agent with its token to populate metrics."
                    />
                  ) : (
                    <div className="stack">
                      <div className="chart-block">
                        <div className="chart-caption">
                          <span>CPU %</span>
                          <span>{formatPercent(latestSample?.cpu_percent ? latestSample.cpu_percent / 100 : 0, 1)}</span>
                        </div>
                        <Sparkline
                          values={chronological.map((sample) => sample.cpu_percent)}
                          tone="good"
                          ariaLabel="CPU history"
                        />
                      </div>
                      <div className="chart-block">
                        <div className="chart-caption">
                          <span>Memory %</span>
                          <span>
                            {formatPercent(
                              latestSample?.memory_percent ? latestSample.memory_percent / 100 : 0,
                              1
                            )}
                          </span>
                        </div>
                        <Sparkline
                          values={chronological.map((sample) => sample.memory_percent)}
                          tone="warn"
                          ariaLabel="Memory history"
                        />
                      </div>
                      <div className="chart-block">
                        <div className="chart-caption">
                          <span>Disk %</span>
                          <span>
                            {formatPercent(
                              latestSample?.disk_percent ? latestSample.disk_percent / 100 : 0,
                              1
                            )}
                          </span>
                        </div>
                        <Sparkline
                          values={chronological.map((sample) => sample.disk_percent)}
                          tone="brand"
                          ariaLabel="Disk history"
                        />
                      </div>
                      <div className="table-wrap">
                        <table className="data-table compact">
                          <thead>
                            <tr>
                              <th>Collected</th>
                              <th>CPU</th>
                              <th>Memory</th>
                              <th>Disk</th>
                            </tr>
                          </thead>
                          <tbody>
                            {samples.slice(0, 10).map((sample) => (
                              <tr key={sample.id}>
                                <td>{formatDate(sample.collected_at)}</td>
                                <td>{formatPercent(sample.cpu_percent / 100, 1)}</td>
                                <td>{formatPercent(sample.memory_percent / 100, 1)}</td>
                                <td>{formatPercent(sample.disk_percent / 100, 1)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}
                </section>
              </>
            ) : (
              <EmptyState title="Select an agent" description="Choose an agent to inspect metrics." />
            )}
          </aside>
        </div>
      )}

      <Modal
        open={createOpen}
        title={provisioned ? "Agent token created" : "Create push-only agent"}
        description={
          provisioned
            ? "Copy the token now. It is stored as a hash and cannot be shown again."
            : "The agent posts metrics to /api/v1/ingest/server using a bearer token."
        }
        onClose={closeModal}
        wide={Boolean(provisioned)}
        footer={
          provisioned ? (
            <button type="button" className="button button-primary" onClick={closeModal}>
              Done
            </button>
          ) : (
            <>
              <button type="button" className="button button-ghost" onClick={closeModal}>
                Cancel
              </button>
              <button
                type="submit"
                form="agent-form"
                className="button button-primary"
                disabled={busy === "create" || projects.length === 0}
              >
                {busy === "create" ? "Creating…" : "Create agent"}
              </button>
            </>
          )
        }
      >
        {provisioned ? (
          <div className="stack">
            <Notice tone="warning">
              This token is shown once. Store it in your agent host&apos;s secret manager, not in
              source control.
            </Notice>
            <div className="token-box">
              <code>{provisioned.token}</code>
              <CopyButton value={provisioned.token} label="Copy token" />
            </div>
            <div className="install-block">
              <h3>Run the agent</h3>
              <p>
                Install the optional dependency, then provide the API URL and token through the
                environment:
              </p>
              <pre>{`pip install "ai-infrastructure-doctor[agent]"

export AID_API_URL="https://your-doctor-host"
export AID_AGENT_TOKEN="${provisioned.token}"
python agent/aid_agent.py`}</pre>
              <p className="muted">
                Windows PowerShell: use <code>$env:AID_API_URL=...</code> and{" "}
                <code>$env:AID_AGENT_TOKEN=...</code>. The agent reports every{" "}
                {provisioned.report_interval_seconds} seconds and never opens a listening port.
              </p>
            </div>
          </div>
        ) : (
          <>
            {formError ? <Notice tone="error">{formError}</Notice> : null}
            {projects.length === 0 ? (
              <EmptyState
                title="No projects"
                description="Create a project before registering an agent."
              />
            ) : (
              <form id="agent-form" className="form-stack" onSubmit={createAgent}>
                <Field label="Project">
                  <select
                    required
                    value={form.project_id}
                    onChange={(event) =>
                      setForm((current) => ({ ...current, project_id: event.target.value }))
                    }
                  >
                    {projects.map((project) => (
                      <option key={project.id} value={project.id}>
                        {project.name}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="Agent name">
                  <input
                    required
                    minLength={2}
                    maxLength={120}
                    value={form.name}
                    onChange={(event) =>
                      setForm((current) => ({ ...current, name: event.target.value }))
                    }
                    placeholder="Edge node · Frankfurt"
                  />
                </Field>
                <Field
                  label="Report interval (seconds)"
                  hint="Server rejects samples sent faster than this interval."
                >
                  <input
                    type="number"
                    min={5}
                    max={3600}
                    value={form.report_interval_seconds}
                    onChange={(event) =>
                      setForm((current) => ({
                        ...current,
                        report_interval_seconds: Number(event.target.value),
                      }))
                    }
                  />
                </Field>
                <div className="hint-panel">
                  <CopyIcon width={16} height={16} />
                  <span>
                    The token is returned once and only a SHA-256 hash plus a short prefix is
                    stored. Revocation is immediate.
                  </span>
                </div>
              </form>
            )}
          </>
        )}
      </Modal>
    </div>
  );
}
