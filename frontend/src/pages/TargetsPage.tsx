import { useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, errorMessage } from "../api/client";
import type { Project, Target } from "../api/types";
import { useAuth } from "../auth/AuthProvider";
import {
  AlertIcon,
  MonitorIcon,
  PlusIcon,
  RefreshIcon,
  SearchIcon,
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
  ScoreRing,
  StatusBadge,
} from "../components/ui";
import { useQuery } from "../hooks/useQuery";
import { timeAgo } from "../utils/format";

export default function TargetsPage() {
  const { orgId, canWrite } = useAuth();
  const navigate = useNavigate();
  const projectsQuery = useQuery<Project[]>(orgId ? `/orgs/${orgId}/projects` : null);
  const targetsQuery = useQuery<Target[]>(orgId ? `/orgs/${orgId}/targets` : null);
  const [projectFilter, setProjectFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [projectModal, setProjectModal] = useState(false);
  const [targetModal, setTargetModal] = useState(false);
  const [projectForm, setProjectForm] = useState({ name: "", description: "" });
  const [targetForm, setTargetForm] = useState({
    name: "",
    url: "",
    project_id: "",
    authorized: false,
  });
  const [formError, setFormError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [queuing, setQueuing] = useState<string | null>(null);

  const projects = projectsQuery.data ?? [];
  const targets = targetsQuery.data ?? [];
  const projectName = (projectId: string) =>
    projects.find((project) => project.id === projectId)?.name ?? "Unknown project";

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return targets.filter((target) => {
      if (projectFilter !== "all" && target.project_id !== projectFilter) {
        return false;
      }
      if (!needle) {
        return true;
      }
      return (
        target.name.toLowerCase().includes(needle) ||
        target.url.toLowerCase().includes(needle) ||
        target.host.toLowerCase().includes(needle)
      );
    });
  }, [targets, projectFilter, search]);

  const unauthorized = targets.filter((target) => !target.authorized).length;
  const monitored = targets.filter((target) => target.monitor_status).length;

  const refresh = () => {
    projectsQuery.refresh();
    targetsQuery.refresh();
  };

  const openTargetModal = () => {
    setFormError(null);
    setTargetForm((current) => ({
      ...current,
      project_id: current.project_id || projects[0]?.id || "",
    }));
    setTargetModal(true);
  };

  const createProject = async (event: FormEvent) => {
    event.preventDefault();
    if (!orgId) return;
    setFormError(null);
    setSubmitting(true);
    try {
      const project = await api.post<Project>(`/orgs/${orgId}/projects`, {
        name: projectForm.name.trim(),
        description: projectForm.description.trim() || null,
      });
      setProjectModal(false);
      setProjectForm({ name: "", description: "" });
      projectsQuery.refresh();
      setMessage(`Project “${project.name}” created.`);
    } catch (exc) {
      setFormError(errorMessage(exc));
    } finally {
      setSubmitting(false);
    }
  };

  const createTarget = async (event: FormEvent) => {
    event.preventDefault();
    if (!orgId) return;
    setFormError(null);
    setSubmitting(true);
    try {
      await api.post<Target>(
        `/orgs/${orgId}/projects/${targetForm.project_id}/targets`,
        {
          name: targetForm.name.trim(),
          url: targetForm.url.trim(),
          authorized: targetForm.authorized,
        }
      );
      setTargetModal(false);
      setTargetForm({ name: "", url: "", project_id: targetForm.project_id, authorized: false });
      refresh();
      setMessage("Target added. Run a diagnostic to establish a baseline.");
    } catch (exc) {
      setFormError(errorMessage(exc));
    } finally {
      setSubmitting(false);
    }
  };

  const runDiagnostic = async (target: Target) => {
    if (!orgId) return;
    setQueuing(target.id);
    setMessage(null);
    try {
      await api.post(`/orgs/${orgId}/targets/${target.id}/diagnostics`);
      navigate(`/targets/${target.id}`);
    } catch (exc) {
      setMessage(errorMessage(exc));
    } finally {
      setQueuing(null);
    }
  };

  const loading = projectsQuery.loading || targetsQuery.loading;
  const error = projectsQuery.error || targetsQuery.error;

  return (
    <div className="page">
      <PageHeader
        eyebrow="Inventory"
        title="Targets"
        subtitle="Authorized websites and APIs that diagnostics and monitors probe."
        actions={
          <>
            <button type="button" className="button button-secondary" onClick={refresh}>
              <RefreshIcon width={16} height={16} />
              Refresh
            </button>
            {canWrite ? (
              <>
                <button
                  type="button"
                  className="button button-ghost"
                  onClick={() => {
                    setFormError(null);
                    setProjectModal(true);
                  }}
                >
                  New project
                </button>
                <button
                  type="button"
                  className="button button-primary"
                  onClick={openTargetModal}
                  disabled={projects.length === 0}
                >
                  <PlusIcon width={16} height={16} />
                  Add target
                </button>
              </>
            ) : null}
          </>
        }
      />

      {error ? <ErrorNotice message={error} onRetry={refresh} /> : null}
      {message ? <Notice tone="info">{message}</Notice> : null}

      <section className="summary-strip">
        <div>
          <span>Projects</span>
          <strong>{projects.length}</strong>
        </div>
        <div>
          <span>Targets</span>
          <strong>{targets.length}</strong>
        </div>
        <div>
          <span>Monitored</span>
          <strong>{monitored}</strong>
        </div>
        <div className={unauthorized ? "summary-warn" : ""}>
          <span>Awaiting authorization</span>
          <strong>{unauthorized}</strong>
        </div>
      </section>

      {loading && targets.length === 0 ? (
        <Loading label="Loading target inventory…" />
      ) : projects.length === 0 ? (
        <EmptyState
          icon={<TargetIcon width={24} height={24} />}
          title="Create a project first"
          description="Projects group authorized targets and keep tenant data organized."
          action={
            canWrite ? (
              <button
                type="button"
                className="button button-primary button-small"
                onClick={() => setProjectModal(true)}
              >
                <PlusIcon width={15} height={15} />
                New project
              </button>
            ) : undefined
          }
        />
      ) : (
        <section className="panel">
          <div className="toolbar">
            <div className="toolbar-group">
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
              <label className="search-field">
                <SearchIcon width={16} height={16} />
                <input
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder="Search name, URL, or host"
                  aria-label="Search targets"
                />
              </label>
            </div>
            <span className="muted">
              {filtered.length} of {targets.length} targets
            </span>
          </div>

          {filtered.length === 0 ? (
            <EmptyState
              icon={<SearchIcon width={22} height={22} />}
              title="No targets match"
              description="Adjust the project filter or search query."
            />
          ) : (
            <div className="table-wrap">
              <table className="data-table target-table">
                <thead>
                  <tr>
                    <th>Target</th>
                    <th>Project</th>
                    <th>Diagnostic</th>
                    <th>Monitor</th>
                    <th>Authorization</th>
                    <th aria-label="Actions" />
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((target) => (
                    <tr key={target.id}>
                      <td>
                        <Link to={`/targets/${target.id}`} className="table-link">
                          <strong>{target.name}</strong>
                          <span>{target.host}</span>
                        </Link>
                      </td>
                      <td>
                        <span className="muted">{projectName(target.project_id)}</span>
                      </td>
                      <td>
                        <div className="score-inline">
                          <ScoreRing score={target.last_score} size={42} />
                          <div className="stack-tight">
                            <span className="muted">{timeAgo(target.last_run_at)}</span>
                            {target.last_run_status ? (
                              <StatusBadge status={target.last_run_status} />
                            ) : null}
                          </div>
                        </div>
                      </td>
                      <td>
                        {target.monitor_status ? (
                          <StatusBadge status={target.monitor_status} />
                        ) : (
                          <span className="muted">Not monitored</span>
                        )}
                      </td>
                      <td>
                        {target.authorized ? (
                          <Badge tone="good">Authorized</Badge>
                        ) : (
                          <Badge tone="warn">
                            <AlertIcon width={12} height={12} /> Pending
                          </Badge>
                        )}
                      </td>
                      <td>
                        <div className="table-actions">
                          <Link
                            to={`/targets/${target.id}`}
                            className="button button-ghost button-small"
                          >
                            Inspect
                          </Link>
                          {canWrite ? (
                            <button
                              type="button"
                              className="button button-secondary button-small"
                              disabled={!target.authorized || !target.enabled || queuing === target.id}
                              onClick={() => runDiagnostic(target)}
                            >
                              {queuing === target.id ? "Queuing…" : "Run"}
                            </button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      <Modal
        open={projectModal}
        title="Create project"
        description="Projects group related targets, monitors, and diagnostics."
        onClose={() => setProjectModal(false)}
        footer={
          <>
            <button
              type="button"
              className="button button-ghost"
              onClick={() => setProjectModal(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              form="project-form"
              className="button button-primary"
              disabled={submitting}
            >
              {submitting ? "Creating…" : "Create project"}
            </button>
          </>
        }
      >
        {formError && projectModal ? <Notice tone="error">{formError}</Notice> : null}
        <form id="project-form" className="form-stack" onSubmit={createProject}>
          <Field label="Project name">
            <input
              required
              minLength={2}
              maxLength={120}
              value={projectForm.name}
              onChange={(event) =>
                setProjectForm((current) => ({ ...current, name: event.target.value }))
              }
              placeholder="Marketing sites"
            />
          </Field>
          <Field label="Description" hint="Optional context for your team.">
            <textarea
              rows={3}
              maxLength={1000}
              value={projectForm.description}
              onChange={(event) =>
                setProjectForm((current) => ({ ...current, description: event.target.value }))
              }
              placeholder="Public-facing web properties"
            />
          </Field>
        </form>
      </Modal>

      <Modal
        open={targetModal}
        title="Add an authorized target"
        description="Only add properties you own or are explicitly permitted to test."
        onClose={() => setTargetModal(false)}
        footer={
          <>
            <button
              type="button"
              className="button button-ghost"
              onClick={() => setTargetModal(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              form="target-form"
              className="button button-primary"
              disabled={submitting}
            >
              {submitting ? "Adding…" : "Add target"}
            </button>
          </>
        }
      >
        {formError && targetModal ? <Notice tone="error">{formError}</Notice> : null}
        <form id="target-form" className="form-stack" onSubmit={createTarget}>
          <Field label="Project">
            <select
              required
              value={targetForm.project_id}
              onChange={(event) =>
                setTargetForm((current) => ({ ...current, project_id: event.target.value }))
              }
            >
              {projects.map((project) => (
                <option key={project.id} value={project.id}>
                  {project.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Target name">
            <input
              required
              minLength={2}
              maxLength={120}
              value={targetForm.name}
              onChange={(event) =>
                setTargetForm((current) => ({ ...current, name: event.target.value }))
              }
              placeholder="Primary website"
            />
          </Field>
          <Field
            label="URL"
            hint="Full http:// or https:// URL. Outbound policy blocks private or metadata addresses."
          >
            <input
              type="url"
              required
              maxLength={2048}
              value={targetForm.url}
              onChange={(event) =>
                setTargetForm((current) => ({ ...current, url: event.target.value }))
              }
              placeholder="https://example.com/"
            />
          </Field>
          <label className="checkbox-field">
            <input
              type="checkbox"
              checked={targetForm.authorized}
              onChange={(event) =>
                setTargetForm((current) => ({ ...current, authorized: event.target.checked }))
              }
            />
            <span>
              I confirm that I own this target or have explicit written authorization to run
              diagnostics and monitoring against it.
            </span>
          </label>
          <div className="hint-panel">
            <MonitorIcon width={17} height={17} />
            <span>
              Diagnostics require this attestation. Monitoring is only enabled after the target
              is authorized.
            </span>
          </div>
        </form>
      </Modal>
    </div>
  );
}
