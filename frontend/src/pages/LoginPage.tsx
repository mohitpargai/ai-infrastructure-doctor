import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import { errorMessage } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { ShieldIcon } from "../components/Icons";
import { Notice } from "../components/ui";

export default function LoginPage() {
  const { login, user, loading } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const from = (location.state as { from?: string } | null)?.from ?? "/dashboard";

  useEffect(() => {
    if (!loading && user) {
      navigate(from, { replace: true });
    }
  }, [loading, user, navigate, from]);

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await login(email.trim(), password);
      navigate(from, { replace: true });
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
          <span className="eyebrow">Diagnostics · Uptime · Telemetry</span>
          <h1>Find the root cause before your users do.</h1>
          <p>
            Authorized website diagnostics, uptime monitoring, server metrics, and LLM
            observability in one operator console.
          </p>
          <ul className="auth-features">
            <li>Evidence-linked root-cause analysis with deterministic fallbacks</li>
            <li>SSRF-hardened outbound checks and tenant-isolated data</li>
            <li>Push-only server agent and provider-level LLM cost telemetry</li>
          </ul>
        </div>
        <div className="auth-footnote">Built by Mohitunii · Production-oriented by design</div>
      </section>

      <section className="auth-panel">
        <div className="auth-card">
          <div className="auth-card-heading">
            <h2>Welcome back</h2>
            <p>Sign in to your operations workspace.</p>
          </div>
          {error ? <Notice tone="error">{error}</Notice> : null}
          <form onSubmit={onSubmit} className="form-stack">
            <label className="field">
              <span className="field-label">Email address</span>
              <input
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                placeholder="you@company.com"
              />
            </label>
            <label className="field">
              <span className="field-label">Password</span>
              <input
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                placeholder="Your password"
              />
            </label>
            <button type="submit" className="button button-primary button-block" disabled={submitting}>
              {submitting ? "Signing in…" : "Sign in"}
            </button>
          </form>
          <p className="auth-switch">
            New here? <Link to="/register">Create an account</Link>
          </p>
        </div>
      </section>
    </div>
  );
}
