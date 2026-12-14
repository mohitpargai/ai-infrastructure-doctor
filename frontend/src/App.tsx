import { useEffect, useState } from "react";
import {
  Navigate,
  NavLink,
  Outlet,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";

import { useAuth } from "./auth/AuthProvider";
import {
  AgentIcon,
  DashboardIcon,
  LlmIcon,
  LogoutIcon,
  MenuIcon,
  MonitorIcon,
  RecommendationIcon,
  ShieldIcon,
  TargetIcon,
} from "./components/Icons";
import { Loading } from "./components/ui";
import AgentsPage from "./pages/AgentsPage";
import DashboardPage from "./pages/DashboardPage";
import LlmPage from "./pages/LlmPage";
import LoginPage from "./pages/LoginPage";
import MonitorsPage from "./pages/MonitorsPage";
import RecommendationsPage from "./pages/RecommendationsPage";
import RegisterPage from "./pages/RegisterPage";
import TargetDetailPage from "./pages/TargetDetailPage";
import TargetsPage from "./pages/TargetsPage";

const NAV_ITEMS = [
  { to: "/dashboard", label: "Overview", icon: DashboardIcon },
  { to: "/targets", label: "Targets", icon: TargetIcon },
  { to: "/monitors", label: "Monitors", icon: MonitorIcon },
  { to: "/agents", label: "Agents", icon: AgentIcon },
  { to: "/llm", label: "LLM observability", icon: LlmIcon },
  { to: "/recommendations", label: "Recommendations", icon: RecommendationIcon },
];

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase())
    .join("");
}

function ProtectedLayout() {
  const { user, loading, memberships, orgId, org, role, setOrg, logout } = useAuth();
  const [mobileOpen, setMobileOpen] = useState(false);
  const location = useLocation();

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname]);

  if (loading) {
    return (
      <div className="boot-screen">
        <div className="brand-mark">
          <ShieldIcon width={26} height={26} />
        </div>
        <Loading label="Restoring your secure session…" />
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }

  return (
    <div className={`app-shell ${mobileOpen ? "nav-open" : ""}`}>
      <aside className="sidebar">
        <div className="sidebar-brand">
          <div className="brand-mark">
            <ShieldIcon width={22} height={22} />
          </div>
          <div>
            <strong>Infra Doctor</strong>
            <span>by Mohitunii</span>
          </div>
        </div>

        <div className="org-switcher">
          <label htmlFor="org-select">Workspace</label>
          <select
            id="org-select"
            value={orgId ?? ""}
            onChange={(event) => setOrg(event.target.value)}
            disabled={memberships.length < 2}
          >
            {memberships.map((membership) => (
              <option key={membership.org_id} value={membership.org_id}>
                {membership.org_name}
              </option>
            ))}
          </select>
          <span className="role-chip">{role || "no role"}</span>
        </div>

        <nav className="sidebar-nav" aria-label="Primary">
          {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
            >
              <Icon width={19} height={19} />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className="user-block">
            <span className="avatar">{initials(user.full_name)}</span>
            <div>
              <strong>{user.full_name}</strong>
              <span>{user.email}</span>
            </div>
          </div>
          <button type="button" className="button button-ghost button-small" onClick={logout}>
            <LogoutIcon width={15} height={15} />
            Sign out
          </button>
        </div>
      </aside>

      <div className="main-column">
        <header className="mobile-bar">
          <button
            type="button"
            className="icon-button"
            aria-label="Open navigation"
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen((value) => !value)}
          >
            <MenuIcon width={20} height={20} />
          </button>
          <span>{org?.org_name ?? "Infra Doctor"}</span>
        </header>
        {mobileOpen ? (
          <button
            type="button"
            className="nav-scrim"
            aria-label="Close navigation"
            onClick={() => setMobileOpen(false)}
          />
        ) : null}
        <main className="main-content">
          <Outlet />
        </main>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/register" element={<RegisterPage />} />
      <Route element={<ProtectedLayout />}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/targets" element={<TargetsPage />} />
        <Route path="/targets/:targetId" element={<TargetDetailPage />} />
        <Route path="/monitors" element={<MonitorsPage />} />
        <Route path="/agents" element={<AgentsPage />} />
        <Route path="/llm" element={<LlmPage />} />
        <Route path="/recommendations" element={<RecommendationsPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  );
}
