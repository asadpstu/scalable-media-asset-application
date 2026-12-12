import { useCallback, useEffect, useState } from "react";
import { Box, ChevronRight, LogOut, Menu, Moon, Search, Sun } from "lucide-react";
import { AdministrationPage } from "@/features/admin/AdministrationPage";
import { ArchitecturePage } from "@/features/architecture/ArchitecturePage";
import { AssetsPage } from "@/features/assets/AssetsPage";
import { LineagePage } from "@/features/lineage/LineagePage";
import { OverviewPage } from "@/features/overview/OverviewPage";
import { PipelineEventsProvider, usePipelineEvents } from "@/entities/pipeline/PipelineEvents";
import { PipelinesPage } from "@/features/pipelines/PipelinesPage";
import { UploadManagerProvider } from "@/features/uploads/UploadManager";
import { UploadPage } from "@/features/uploads/UploadPage";
import { initials } from "@/shared/lib/format";
import { Button, ErrorBoundary, IconButton, StatusDot, ToastProvider } from "@/shared/ui";
import { AccessScreen } from "./AccessScreen";
import { ActivityCenter } from "./ActivityCenter";
import { CommandPalette } from "./CommandPalette";
import { NAVIGATION, navItem } from "./navigation";
import type { PageProps } from "@/entities";
import { type Page, type Route, useHashRoute } from "@/shared/lib/routing";
import { useSession } from "./useSession";
import { useTheme } from "./useTheme";

const PAGES: Record<Page, (props: PageProps) => JSX.Element> = {
  overview: OverviewPage,
  assets: AssetsPage,
  upload: UploadPage,
  lineage: LineagePage,
  pipelines: PipelinesPage,
  architecture: ArchitecturePage,
  administration: AdministrationPage,
};

function LiveIndicator() {
  const { connected, reconnecting } = usePipelineEvents();
  const tone = connected ? "success" : reconnecting ? "warning" : "neutral";
  const label = connected ? "Live" : reconnecting ? "Reconnecting" : "Offline";
  return (
    <span className="connection" title={`Live updates: ${label.toLowerCase()}`}>
      <StatusDot tone={tone} pulse={connected}>
        <span className="connection__label">{label}</span>
      </StatusDot>
    </span>
  );
}

interface ShellProps {
  token: string;
  user: PageProps["user"];
  signOut: () => void;
  theme: "light" | "dark";
  toggleTheme: () => void;
}

function Shell({ token, user, signOut, theme, toggleTheme }: ShellProps) {
  const [route, navigate] = useHashRoute();
  const [navOpen, setNavOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);

  const isPlatformAdmin = user?.role === "platform_admin";
  const page: Page = route.page === "administration" && user && !isPlatformAdmin ? "overview" : route.page;
  const current = navItem(page);

  const go = useCallback(
    (next: Route) => {
      navigate(next);
      setNavOpen(false);
      window.scrollTo({ top: 0 });
    },
    [navigate],
  );
  const openPipeline = useCallback((id: string) => go({ page: "pipelines", id }), [go]);
  const openAsset = useCallback((id: string) => go({ page: "assets", id }), [go]);

  useEffect(() => {
    document.title = `${current.label} · Media Asset Console`;
  }, [current.label]);

  // every way of changing page (links, palette, back button) starts at the top
  useEffect(() => {
    window.scrollTo({ top: 0 });
    setNavOpen(false);
  }, [page]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const visible = NAVIGATION.filter((item) => !item.platformAdminOnly || isPlatformAdmin);
  const sections = [...new Set(visible.map((item) => item.section))];
  const PageComponent = PAGES[page];
  const isMac = /Mac|iPhone|iPad/.test(navigator.userAgent);

  return (
    <UploadManagerProvider token={token} onOpenPipeline={openPipeline} onOpenAsset={openAsset}>
      <div className="shell" data-nav-open={navOpen}>
        <a className="skip-link" href="#main" onClick={(event) => { event.preventDefault(); document.getElementById("main")?.focus(); }}>
          Skip to content
        </a>
        <aside className="sidebar" aria-label="Main navigation">
          <div className="sidebar__brand">
            <div className="brand-mark" aria-hidden><Box size={18} /></div>
            <div className="sidebar__brand-text">
              <strong>Media Assets</strong>
              <span>Asset console</span>
            </div>
          </div>
          <nav className="sidebar__nav">
            {sections.map((section) => (
              <div key={section} style={{ display: "contents" }}>
                <div className="nav-section">{section}</div>
                {visible
                  .filter((item) => item.section === section)
                  .map((item) => {
                    const Icon = item.icon;
                    return (
                      <button
                        key={item.page}
                        type="button"
                        className="nav-item"
                        aria-current={page === item.page ? "page" : undefined}
                        title={item.label}
                        onClick={() => go({ page: item.page })}
                      >
                        <Icon size={19} aria-hidden />
                        <span className="nav-item__label">{item.label}</span>
                      </button>
                    );
                  })}
              </div>
            ))}
          </nav>
          <div className="sidebar__footer">
            <div className="workspace-card" title={user ? `${user.tenant_name} · ${user.email}` : undefined}>
              <span className="avatar" aria-hidden>{initials(user?.tenant_name ?? "Workspace")}</span>
              <div className="workspace-card__text">
                <strong className="truncate">{user?.tenant_name ?? "Loading…"}</strong>
                <span className="truncate">{user?.email ?? ""}</span>
              </div>
            </div>
            <Button variant="ghost" icon={LogOut} onClick={signOut} block aria-label="Sign out">
              <span>Sign out</span>
            </Button>
          </div>
        </aside>
        <div className="scrim" onClick={() => setNavOpen(false)} aria-hidden />

        <div className="main">
          <header className="topbar">
            <span className="topbar__menu">
              <IconButton icon={Menu} label="Open navigation" onClick={() => setNavOpen(true)} />
            </span>
            <nav className="breadcrumb" aria-label="Breadcrumb">
              <span>{current.section}</span>
              <ChevronRight size={14} aria-hidden />
              <strong>{current.label}</strong>
            </nav>
            <span className="topbar__spacer" />
            <button type="button" className="search-trigger" onClick={() => setPaletteOpen(true)} aria-label="Search and commands">
              <Search size={16} aria-hidden />
              <span>Search or jump to…</span>
              <kbd>{isMac ? "⌘" : "Ctrl"}</kbd>
              <kbd>K</kbd>
            </button>
            <div className="topbar__actions">
              <LiveIndicator />
              <ActivityCenter token={token} onOpenPipeline={openPipeline} />
              <IconButton icon={theme === "dark" ? Sun : Moon} label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"} onClick={toggleTheme} />
            </div>
          </header>
          <main className="content" id="main" tabIndex={-1}>
            <ErrorBoundary resetKey={page}>
              <PageComponent key={page} token={token} user={user} routeId={route.page === page ? route.id : undefined} navigate={go} />
            </ErrorBoundary>
          </main>
        </div>
      </div>
      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        token={token}
        isPlatformAdmin={isPlatformAdmin}
        theme={theme}
        onNavigate={go}
        onToggleTheme={toggleTheme}
        onSignOut={signOut}
      />
    </UploadManagerProvider>
  );
}

export default function App() {
  const { token, user, signIn, signOut } = useSession();
  const { theme, toggle } = useTheme();

  return (
    <ErrorBoundary fullPage>
      <ToastProvider>
        {token ? (
          <PipelineEventsProvider token={token} onOpen={(id) => (window.location.hash = `#/pipelines/${encodeURIComponent(id)}`)}>
            <Shell token={token} user={user} signOut={signOut} theme={theme} toggleTheme={toggle} />
          </PipelineEventsProvider>
        ) : (
          <AccessScreen onAuthenticated={signIn} theme={theme} onToggleTheme={toggle} />
        )}
      </ToastProvider>
    </ErrorBoundary>
  );
}
