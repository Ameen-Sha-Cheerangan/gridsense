import { Component, useState, type ErrorInfo, type FormEvent, type ReactElement, type ReactNode } from "react";
import { Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate } from "react-router-dom";

import type { Role } from "../api/types";
import { AnomalyInbox } from "../features/anomalies/AnomalyInbox";
import { ForecastExplorer } from "../features/forecast/ForecastExplorer";
import { KnowledgeAssistant } from "../features/knowledge/KnowledgeAssistant";
import { OperationsConsole } from "../features/operations/OperationsConsole";
import { OperatorHome } from "../features/platform/OperatorHome";
import { PlatformHealth } from "../features/platform/PlatformHealth";
import { ErrorBox } from "../shared/states";
import { RequireAuth, useAuth } from "./auth";

// Which roles see which panel (admin sees everything). Mirrors the services' own checks.
const PANELS: { path: string; label: string; roles: Role[]; element: ReactElement }[] = [
  { path: "/anomalies", label: "Anomaly Inbox", roles: ["operator"], element: <AnomalyInbox /> },
  { path: "/forecast", label: "Forecast Explorer", roles: ["operator", "planner"], element: <ForecastExplorer /> },
  { path: "/knowledge", label: "Knowledge Assistant", roles: ["operator", "engineer"], element: <KnowledgeAssistant /> },
  { path: "/operations", label: "Operations Console", roles: ["operator"], element: <OperationsConsole /> },
  { path: "/platform", label: "Platform Health", roles: ["admin"], element: <PlatformHealth /> },
];

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<RequireAuth><Shell /></RequireAuth>}>
        <Route index element={<OperatorHome />} />
        {PANELS.map((p) => (
          <Route key={p.path} path={p.path} element={<RequireAuth roles={p.roles}>{p.element}</RequireAuth>} />
        ))}
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

/** A rendering bug in one panel shows an error there instead of a blank page; navigating away resets it. */
class PanelBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("panel crashed", error, info.componentStack);
  }
  render() {
    return this.state.error
      ? <div className="page"><ErrorBox error={this.state.error} onRetry={() => this.setState({ error: null })} /></div>
      : this.props.children;
  }
}

function Shell() {
  const { user, logout } = useAuth();
  const location = useLocation();
  const visible = PANELS.filter((p) => user?.role === "admin" || (user && p.roles.includes(user.role)));
  return (
    <div className="shell">
      <a className="skip" href="#main">Skip to content</a>
      <nav className="side" aria-label="Main">
        <div className="brand">GridSense</div>
        <NavLink to="/" end>Home</NavLink>
        {visible.map((p) => <NavLink key={p.path} to={p.path}>{p.label}</NavLink>)}
        <div className="who">
          <span>{user?.username}</span> <span className="muted small">{user?.role}</span>
          <button className="btn btn-quiet small" onClick={logout}>Sign out</button>
        </div>
      </nav>
      <main id="main"><PanelBoundary key={location.pathname}><Outlet /></PanelBoundary></main>
    </div>
  );
}

function Login() {
  const { user, login } = useAuth();
  const navigate = useNavigate();
  const from = (useLocation().state as { from?: string } | null)?.from ?? "/";
  const [username, setUsername] = useState("operator");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  if (user) return <Navigate to={from} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
      navigate(from, { replace: true });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <form className="card form" onSubmit={submit}>
        <h1>GridSense</h1>
        <p className="muted">Sign in to the operations console.</p>
        <label>User <select value={username} onChange={(e) => setUsername(e.target.value)}>
          {["operator", "engineer", "planner", "admin"].map((u) => <option key={u}>{u}</option>)}
        </select></label>
        <label>Password <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus required /></label>
        <button className="btn" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        {error != null && <ErrorBox error={error} />}
      </form>
    </div>
  );
}
