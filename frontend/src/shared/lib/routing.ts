/**
 * Minimal hash router: deep links such as `#/lineage/<asset-id>` survive
 * reloads and can be shared, without a router dependency or server rewrites.
 */
import { useCallback, useEffect, useState } from "react";

export type Page = "overview" | "assets" | "upload" | "lineage" | "pipelines" | "architecture" | "administration" | "account";

export const PAGES: readonly Page[] = ["overview", "assets", "upload", "lineage", "pipelines", "architecture", "administration", "account"];

export interface Route {
  page: Page;
  id?: string;
}

export function parseRoute(hash: string): Route {
  const [page, id] = hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  return PAGES.includes(page as Page) ? { page: page as Page, id: id || undefined } : { page: "overview" };
}

export function formatRoute(route: Route): string {
  return `#/${route.page}${route.id ? `/${encodeURIComponent(route.id)}` : ""}`;
}

export function useHashRoute(): [Route, (route: Route) => void] {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  const navigate = useCallback((next: Route) => {
    const hash = formatRoute(next);
    if (window.location.hash !== hash) window.location.hash = hash;
    else setRoute(next);
  }, []);
  return [route, navigate];
}
