import type { Route } from "@/shared/lib/routing";
import type { CurrentUser } from "../system";

/** Every page receives the same props: no per-page callback plumbing. */
export interface PageProps {
  token: string;
  user: CurrentUser | null;
  /** The id segment of the current route (asset or execution id), if any. */
  routeId?: string;
  navigate: (route: Route) => void;
}
