import React, { useEffect, useState } from "react";
import {
  Activity,
  Boxes,
  Box,
  Building2,
  Database,
  GitBranch,
  LayoutDashboard,
  LogOut,
  Menu,
  Upload,
  X,
  type LucideIcon,
} from "lucide-react";
import { api, login, setupStatus, setupWorkspace } from "./api";
import { AdministrationPage } from "./pages/AdministrationPage";
import { ArchitecturePage } from "./pages/ArchitecturePage";
import { AssetsPage } from "./pages/AssetsPage";
import { LineagePage } from "./pages/LineagePage";
import { OverviewPage } from "./pages/OverviewPage";
import { PipelinesPage } from "./pages/PipelinesPage";
import { UploadPage } from "./pages/UploadPage";
import type { CurrentUser } from "./types";

type Page = "overview" | "assets" | "upload" | "lineage" | "pipelines" | "architecture" | "administration";

const TOKEN_KEY = "scalable-media-asset-server-token";

const navigation: Array<[Page, LucideIcon, string]> = [
  ["overview", LayoutDashboard, "Overview"],
  ["assets", Boxes, "Assets"],
  ["upload", Upload, "Upload"],
  ["lineage", GitBranch, "Lineage"],
  ["pipelines", Activity, "Pipeline Live View"],
  ["architecture", Database, "Architecture"],
];

const platformNavigation: Array<[Page, LucideIcon, string]> = [
  ["administration", Building2, "Administration"],
];

export default function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem(TOKEN_KEY) ?? "");
  const [currentUser, setCurrentUser] = useState<CurrentUser | null>(null);
  const [page, setPage] = useState<Page>("overview");
  const [lineageAssetId, setLineageAssetId] = useState("");
  const [pipelineExecutionId, setPipelineExecutionId] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    const handler = () => {
      sessionStorage.removeItem(TOKEN_KEY);
      setToken("");
      setCurrentUser(null);
    };
    window.addEventListener("smas:unauthorized", handler);
    return () => window.removeEventListener("smas:unauthorized", handler);
  }, []);

  useEffect(() => {
    if (!token) return;
    api<CurrentUser>("/auth/me", token).then(setCurrentUser).catch(() => undefined);
  }, [token]);

  const signIn = (value: string) => {
    sessionStorage.setItem(TOKEN_KEY, value);
    setToken(value);
  };

  const signOut = () => {
    sessionStorage.removeItem(TOKEN_KEY);
    setToken("");
    setCurrentUser(null);
  };

  const navigate = (target: Page) => {
    setPage(target);
    setMenuOpen(false);
  };

  if (!token) return <AccessScreen onAuthenticated={signIn} />;

  const openLineage = (assetId: string) => {
    setLineageAssetId(assetId);
    navigate("lineage");
  };

  const visibleNavigation = currentUser?.role === "platform_admin"
    ? [...navigation, ...platformNavigation]
    : navigation;

  const openPipeline = (executionId: string) => {
    setPipelineExecutionId(executionId);
    navigate("pipelines");
  };

  return (
    <div className="app-shell">
      <button className="mobile-menu-button" onClick={() => setMenuOpen(true)} aria-label="Open navigation"><Menu /></button>
      <aside className={`sidebar ${menuOpen ? "open" : ""}`}>
        <div className="sidebar-brand">
          <div className="brand-mark"><Box /></div>
          <div><strong>Scalable Media</strong><span>Asset Server</span></div>
          <button className="mobile-close" onClick={() => setMenuOpen(false)}><X /></button>
        </div>
        <nav>
          <span className="nav-label">Workspace</span>
          {visibleNavigation.map(([id, Icon, label]) => (
            <button key={id} className={page === id ? "active" : ""} onClick={() => navigate(id)}>
              <Icon size={18} /><span>{label}</span>
            </button>
          ))}
        </nav>
        <div className="sidebar-footer">
          <div className="tenant-card">
            <span>{initials(currentUser?.tenant_name ?? "Workspace")}</span>
            <div><strong>{currentUser?.tenant_name ?? "Workspace"}</strong><small>{currentUser?.email ?? "Loading account…"}</small></div>
          </div>
          <button className="signout-button" onClick={signOut}><LogOut size={17} />Sign out</button>
        </div>
      </aside>
      {menuOpen && <div className="sidebar-scrim" onClick={() => setMenuOpen(false)} />}

      <main className="main-area">
        <header className="topbar">
          <div><span className="breadcrumb">Scalable Media Asset Server / {visibleNavigation.find(([id]) => id === page)?.[2]}</span><h1>{pageTitle(page)}</h1></div>
          <div className="environment-chip"><span />Local Docker · v3.2.0</div>
        </header>
        <div className="page-content">
          {page === "overview" && <OverviewPage token={token} onPipeline={openPipeline} />}
          {page === "assets" && <AssetsPage token={token} onOpenLineage={openLineage} onOpenPipeline={openPipeline} />}
          {page === "upload" && <UploadPage token={token} onPipeline={openPipeline} />}
          {page === "lineage" && <LineagePage token={token} initialAssetId={lineageAssetId} />}
          {page === "pipelines" && <PipelinesPage token={token} initialExecutionId={pipelineExecutionId} onOpenLineage={openLineage} />}
          {page === "architecture" && <ArchitecturePage />}
          {page === "administration" && currentUser?.role === "platform_admin" && <AdministrationPage token={token} />}
        </div>
      </main>
    </div>
  );
}

function AccessScreen({ onAuthenticated }: { onAuthenticated: (token: string) => void }) {
  const [setupRequired, setSetupRequired] = useState<boolean | null>(null);
  const [tenantName, setTenantName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    setupStatus()
      .then((result) => setSetupRequired(result.setup_required))
      .catch((caught) => setError(caught instanceof Error ? caught.message : "Unable to reach the API"));
  }, []);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (setupRequired === null) return;
    setLoading(true);
    setError("");
    try {
      const accessToken = setupRequired
        ? await setupWorkspace(tenantName, email, password)
        : await login(email, password);
      onAuthenticated(accessToken);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Unable to continue");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="login-screen">
      <section className="login-story">
        <div className="login-brand"><div className="brand-mark"><Box /></div><strong>Scalable Media Asset Server</strong></div>
        <div>
          <span className="eyebrow">ROBOT MEDIA INFRASTRUCTURE</span>
          <h1>Store once.<br />Trace every derivative.</h1>
          <p>Direct multipart upload, durable UUID assets, real FFmpeg processing, searchable metadata, and bidirectional transformation lineage.</p>
        </div>
        <div className="login-flow"><span>Upload</span><i>→</i><span>Process</span><i>→</i><span>Trace</span><i>→</i><span>Deliver</span></div>
      </section>
      <form className="login-card" onSubmit={submit}>
        <div>
          <span className="eyebrow">{setupRequired ? "FIRST-RUN SETUP" : "SECURE ACCESS"}</span>
          <h2>{setupRequired ? "Create your workspace" : "Sign in"}</h2>
          <p>{setupRequired ? "The installation starts empty. This administrator creates and owns the first workspace." : "Use the administrator account created during first-run setup."}</p>
        </div>
        {setupRequired && <label>Workspace name<input value={tenantName} onChange={(event) => setTenantName(event.target.value)} required minLength={2} placeholder="Robotics Platform Team" /></label>}
        <label>Email<input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required autoComplete="username" placeholder="admin@example.com" /></label>
        <label>Password<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} required minLength={setupRequired ? 10 : undefined} autoComplete={setupRequired ? "new-password" : "current-password"} /></label>
        {error && <div className="alert error-alert">{error}</div>}
        <button className="primary-button login-submit" disabled={loading || setupRequired === null}>
          {loading ? "Working…" : setupRequired ? "Create workspace" : "Sign in"}
        </button>
        <div className="access-note">Tenant data is isolated by JWT claims, database filters, object-key prefixes, quotas, and worker queues.</div>
      </form>
    </div>
  );
}

function initials(value: string): string {
  return value.split(/\s+/).filter(Boolean).slice(0, 2).map((part) => part[0]?.toUpperCase()).join("") || "WS";
}

function pageTitle(page: Page): string {
  return ({
    overview: "Platform overview",
    assets: "Asset browser",
    upload: "Media ingestion",
    lineage: "Lineage explorer",
    pipelines: "Pipeline operations",
    architecture: "System architecture",
    administration: "Workspace administration",
  } as Record<Page, string>)[page];
}
