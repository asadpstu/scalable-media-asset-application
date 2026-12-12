import { createContext, useContext, type ReactNode } from "react";

/** Account-level actions the shell owns; pages call them without prop plumbing. */
export interface SessionActions {
  signOut: () => Promise<void>;
  signOutEverywhere: () => Promise<void>;
  /** Install a freshly issued access token (after a password change). */
  adoptToken: (accessToken: string, expiresInSeconds: number) => void;
}

const SessionActionsContext = createContext<SessionActions | null>(null);

export function SessionActionsProvider({ value, children }: { value: SessionActions; children: ReactNode }) {
  return <SessionActionsContext.Provider value={value}>{children}</SessionActionsContext.Provider>;
}

export function useSessionActions(): SessionActions {
  const actions = useContext(SessionActionsContext);
  if (!actions) throw new Error("useSessionActions must be used inside SessionActionsProvider");
  return actions;
}
