import { lazy, Suspense, useCallback, useEffect, useMemo, useState, type ComponentType } from "react";
import { Box, ChevronRight, Menu, Moon, PanelLeftClose, PanelLeftOpen, Search, Sun } from "lucide-react";
import { PipelineEventsProvider, usePipelineEvents } from "@/entities/pipeline/PipelineEvents";
import { UploadManagerProvider } from "@/features/uploads/UploadManager";
import { SessionActionsProvider, type SessionActions } from "@/entities/session/SessionActions";
import { readPreference, writePreference } from "@/shared/lib/preferences";
import { ErrorBoundary, IconButton, SkeletonRows, StatusDot, ToastProvider } from "@/shared/ui";
import { AccessScreen } from "./AccessScreen";
import { ActivityCenter } from "./ActivityCenter";
import { CommandPalette } from "./CommandPalette";
import { NAVIGATION, navItem } from "./navigation";
import type { PageProps } from "@/entities";
import { type Page, type Route, useHashRoute } from "@/shared/lib/routing";
import { useSession } from "./useSession";
import { useTheme } from "./useTheme";
import { UserMenu } from "./UserMenu";
import { entityCrumb } from "./breadcrumbs";

/** Each page is its own chunk: the first load carries only the shell and the page opened. */
function lazyPage<K extends string>(load: () => Promise<Record<K, ComponentType<PageProps>>>, name: K) {
  return lazy(() => load().then((module) => ({ default: module[name] })));
}

const PAGES: Record<Page, ComponentType<PageProps>> = {
  overview: lazyPage(() => import("@/features/overview/OverviewPage"), "OverviewPage"),
  assets: lazyPage(() => import("@/features/assets/AssetsPage"), "AssetsPage"),
  upload: lazyPage(() => import("@/features/uploads/UploadPage"), "UploadPage"),
  lineage: lazyPage(() => import("@/features/lineage/LineagePage"), "LineagePage"),
  pipelines: lazyPage(() => import("@/features/pipelines/PipelinesPage"), "PipelinesPage"),
  architecture: lazyPage(() => import("@/features/architecture/ArchitecturePage"), "ArchitecturePage"),
  administration: lazyPage(() => import("@/features/admin/AdministrationPage"), "AdministrationPage"),
  account: lazyPage(() => import("@/features/account/AccountPage"), "AccountPage"),
};

function LiveIndicator() {
  const { connected, reconnecting } = usePipelineEvents();
  const tone = connected ? "success" : reconnecting ? "warning" : "neutral";
  const label = connected ? "Live" : reconnecting ? "Reconnecting" : "Offline";
  return (
    <span className="connection" data-tone={tone} title={`Live updates: ${label.toLowerCase()}`}>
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
  signOutEverywhere: () => void;
  theme: "light" | "dark";
  toggleTheme: () => void;
}

const RAIL_STATES = ["expanded", "collapsed"] as const;

export function Shell({ token, user, signOut, signOutEverywhere, theme, toggleTheme }: ShellProps) {
  const [route, navigate] = useHashRoute();
  const [navOpen, setNavOpen] = useState(false);
  // Desktop only: a collapsed sidebar becomes an icon rail (remembered per browser).
  const [rail, setRail] = useState(() => readPreference("sidebar", "expanded", RAIL_STATES) === "collapsed");
  const toggleRail = () =>
    setRail((value) => {
      writePreference("sidebar", value ? "expanded" : "collapsed");
      return !value;
    });
  const [paletteOpen, setPaletteOpen] = useState(false);

  const isPlatformAdmin = user?.role === "platform_admin";
  const page: Page = route.page === "administration" && user && !isPlatformAdmin ? "overview" : route.page;
  const current = navItem(page);
  const crumb = route.page === page ? entityCrumb(page, route.id) : null;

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
      <div className="shell" data-nav-open={navOpen} data-rail={rail || undefined}>
        <a className="skip-link" href="#main" onClick={(event) => { event.preventDefault(); document.getElementById("main")?.focus(); }}>
          Skip to content
        </a>
        <aside className="sidebar" id="sidebar" aria-label="Main navigation">
          <div className="sidebar__brand">
            <div className="brand-mark" aria-hidden><Box size={18} /></div>
            <div className="sidebar__brand-text">
              <strong>Media Assets</strong>
              <span>Asset console</span>
            </div>
          </div>
          <nav className="sidebar__nav" aria-label="Main">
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
            <UserMenu
              user={user}
              theme={theme}
              onAccount={() => go({ page: "account" })}
              onToggleTheme={toggleTheme}
              onSignOut={() => void signOut()}
              onSignOutEverywhere={() => void signOutEverywhere()}
            />
            <button
              type="button"
              className="rail-toggle"
              aria-controls="sidebar"
              aria-expanded={!rail}
              onClick={toggleRail}
              title={rail ? "Expand sidebar" : "Collapse sidebar"}
            >
              {rail ? <PanelLeftOpen size={18} aria-hidden /> : <PanelLeftClose size={18} aria-hidden />}
              <span className="rail-toggle__label">{rail ? "Expand sidebar" : "Collapse sidebar"}</span>
            </button>
          </div>
        </aside>
        <div className="scrim" onClick={() => setNavOpen(false)} aria-hidden />

        <div className="main">
          <header className="topbar">
            <span className="topbar__menu">
              <IconButton icon={Menu} label="Open navigation" onClick={() => setNavOpen(true)} />
            </span>
            <nav className="breadcrumb" aria-label="Breadcrumb">
              <ol>
                <li><span>{current.section}</span></li>
                <li>
                  <ChevronRight size={14} aria-hidden />
                  {crumb ? (
                    <a href={`#/${page}`} onClick={(event) => { event.preventDefault(); go({ page }); }}>{current.label}</a>
                  ) : (
                    <strong aria-current="page">{current.label}</strong>
                  )}
                </li>
                {crumb && (
                  <li>
                    <ChevronRight size={14} aria-hidden />
                    <strong aria-current="page" title={crumb.title} className="num">{crumb.label}</strong>
                  </li>
                )}
              </ol>
            </nav>
            <span className="topbar__spacer" />
            {/* the visible text is the accessible name (WCAG 2.5.3); the shortcut is announced via aria-keyshortcuts */}
            <button type="button" className="search-trigger" onClick={() => setPaletteOpen(true)} aria-haspopup="dialog" aria-keyshortcuts={isMac ? "Meta+K" : "Control+K"}>
              <Search size={16} aria-hidden />
              <span>Search or jump to…</span>
              <kbd aria-hidden>{isMac ? "⌘" : "Ctrl"}</kbd>
              <kbd aria-hidden>K</kbd>
            </button>
            <div className="topbar__actions">
              <LiveIndicator />
              <ActivityCenter token={token} onOpenPipeline={openPipeline} />
              <IconButton icon={theme === "dark" ? Sun : Moon} label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"} onClick={toggleTheme} />
            </div>
          </header>
          <main className="content" id="main" tabIndex={-1}>
            <ErrorBoundary resetKey={page}>
              <Suspense fallback={<div role="status" aria-label="Loading page"><SkeletonRows rows={4} height={72} /></div>}>
                <PageComponent key={page} token={token} user={user} routeId={route.page === page ? route.id : undefined} navigate={go} />
              </Suspense>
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
  const { token, user, ready, signIn, signOut, signOutEverywhere } = useSession();
  const { theme, toggle } = useTheme();
  const actions = useMemo<SessionActions>(() => ({ signOut, signOutEverywhere, adoptToken: signIn }), [signIn, signOut, signOutEverywhere]);

  if (!ready) {
    return (
      <div className="boot-screen" role="status" aria-live="polite">
        <span className="spinner" aria-hidden="true" />
        <span>Restoring your session…</span>
      </div>
    );
  }

  return (
    <ErrorBoundary fullPage>
      <ToastProvider>
        {token ? (
          <PipelineEventsProvider token={token} onOpen={(id) => (window.location.hash = `#/pipelines/${encodeURIComponent(id)}`)}>
            <SessionActionsProvider value={actions}>
              <Shell token={token} user={user} signOut={signOut} signOutEverywhere={signOutEverywhere} theme={theme} toggleTheme={toggle} />
            </SessionActionsProvider>
          </PipelineEventsProvider>
        ) : (
          <AccessScreen onAuthenticated={signIn} theme={theme} onToggleTheme={toggle} />
        )}
      </ToastProvider>
    </ErrorBoundary>
  );
}
