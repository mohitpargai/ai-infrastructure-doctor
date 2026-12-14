import { useEffect, useState, type ChangeEvent, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";

import { errorMessage } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { ShieldIcon } from "../components/Icons";
import { Notice } from "../components/ui";

export default function RegisterPage() {
  const { register, user, loading } = useAuth();
  const navigate = useNavigate();
  const [form, setForm] = useState({
    full_name: "",
    org_name: "",
    email: "",
    password: "",
  });
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!loading && user) {
      navigate("/dashboard", { replace: true });
    }
  }, [loading, user, navigate]);

  const update = (key: keyof typeof form) => (event: ChangeEvent<HTMLInputElement>) => {
    setForm((current) => ({ ...current, [key]: event.target.value }));
  };

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await register({
        full_name: form.full_name.trim(),
        org_name: form.org_name.trim(),
        email: form.email.trim(),
        password: form.password,
      });
      navigate("/dashboard", { replace: true });
    } catch (exc) {
      setError(errorMessage(exc));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-page">
      <section className="auth-hero">
        <div className="auth-brand">
          <div className="brand-mark brand-mark-large">
            <ShieldIcon width={28} height={28} />
          </div>
          <span>AI Infrastructure Doctor</span>
        </div>
        <div className="auth-copy">
          <span className="eyebrow">Start with one target</span>
          <h1>Your infrastructure, explained with evidence.</h1>
          <p>
            Create a workspace, authorize the sites you own, and turn raw checks into a
            prioritized remediation plan.
          </p>
          <ul className="auth-features">
            <li>No inbound access required for server telemetry</li>
            <li>Deterministic results even when no LLM is configured</li>
            <li>Role-aware teams, audit trails, and org isolation</li>
          </ul>
        </div>
        <div className="auth-footnote">Built by Mohitunii · Production-oriented by design</div>
      </section>

      <section className="auth-panel">
        <div className="auth-card">
          <div className="auth-card-heading">
            <h2>Create your workspace</h2>
            <p>The first account becomes the workspace owner.</p>
          </div>
          {error ? <Notice tone="error">{error}</Notice> : null}
          <form onSubmit={onSubmit} className="form-stack">
            <div className="form-grid">
              <label className="field">
                <span className="field-label">Full name</span>
                <input
                  required
                  minLength={2}
                  autoComplete="name"
                  value={form.full_name}
                  onChange={update("full_name")}
                  placeholder="Mohit Unii"
                />
              </label>
              <label className="field">
                <span className="field-label">Workspace name</span>
                <input
                  required
                  minLength={2}
                  value={form.org_name}
                  onChange={update("org_name")}
                  placeholder="Acme Cloud"
                />
              </label>
            </div>
            <label className="field">
              <span className="field-label">Email address</span>
              <input
                type="email"
                required
                autoComplete="email"
                value={form.email}
                onChange={update("email")}
                placeholder="you@company.com"
              />
            </label>
            <label className="field">
              <span className="field-label">Password</span>
              <input
                type="password"
                required
                minLength={12}
                autoComplete="new-password"
                value={form.password}
                onChange={update("password")}
                placeholder="At least 12 characters"
              />
              <span className="field-hint">Use 12+ characters and avoid common passwords.</span>
            </label>
            <button type="submit" className="button button-primary button-block" disabled={submitting}>
              {submitting ? "Creating workspace…" : "Create workspace"}
            </button>
          </form>
          <p className="auth-switch">
            Already have an account? <Link to="/login">Sign in</Link>
          </p>
        </div>
      </section>
    </div>
  );
}
