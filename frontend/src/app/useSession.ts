/**
 * Session state.
 *
 * - The short-lived access token (15 min) lives in sessionStorage with its expiry.
 * - The refresh token is an HttpOnly cookie the page can never read. It is rotated
 *   a minute before the access token expires, on any 401 (via the API client's
 *   single-flight refresher), and on load, so a reload or a new tab signs in silently.
 * - Signing out revokes the session on the server; "sign out everywhere" revokes all.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { CurrentUser } from "@/entities";
import { UNAUTHORIZED_EVENT, setTokenRefresher } from "@/shared/api/client";
import { authApi } from "@/entities/session/api";

const TOKEN_KEY = "scalable-media-asset-server-token";
const EXPIRY_KEY = `${TOKEN_KEY}:expires`;
const REFRESH_LEAD_MS = 60_000;

function storedToken(): string {
  const token = sessionStorage.getItem(TOKEN_KEY) ?? "";
  const expires = Number(sessionStorage.getItem(EXPIRY_KEY) ?? 0);
  if (token && expires && Date.now() >= expires) {
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(EXPIRY_KEY);
    return "";
  }
  return token;
}

function clearStored(): void {
  sessionStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(EXPIRY_KEY);
}

export function useSession() {
  const [token, setToken] = useState(storedToken);
  const [user, setUser] = useState<CurrentUser | null>(null);
  // Until the silent refresh on load has answered, the console shows neither the app nor the login.
  const [ready, setReady] = useState(() => Boolean(storedToken()));
  const tokenRef = useRef(token);
  tokenRef.current = token;

  const forget = useCallback(() => {
    clearStored();
    setToken("");
    setUser(null);
  }, []);

  const signIn = useCallback((value: string, expiresInSeconds: number) => {
    sessionStorage.setItem(TOKEN_KEY, value);
    sessionStorage.setItem(EXPIRY_KEY, String(Date.now() + Math.max(0, expiresInSeconds - 5) * 1000));
    setToken(value);
    setReady(true);
  }, []);

  const renew = useCallback(async (): Promise<string | null> => {
    try {
      const response = await authApi.refresh();
      signIn(response.access_token, response.expires_in_seconds);
      return response.access_token;
    } catch {
      forget();
      return null;
    }
  }, [forget, signIn]);

  const signOut = useCallback(async () => {
    const current = tokenRef.current;
    forget();
    if (current) await authApi.logout(current).catch(() => undefined);
  }, [forget]);

  const signOutEverywhere = useCallback(async () => {
    const current = tokenRef.current;
    if (current) await authApi.logoutAll(current).catch(() => undefined);
    forget();
  }, [forget]);

  useEffect(() => {
    setTokenRefresher(renew);
    return () => setTokenRefresher(null);
  }, [renew]);

  // Reload or new tab: try the refresh cookie once before showing the sign-in screen.
  useEffect(() => {
    if (ready) return;
    void renew().finally(() => setReady(true));
  }, [ready, renew]);

  useEffect(() => {
    window.addEventListener(UNAUTHORIZED_EVENT, forget);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, forget);
  }, [forget]);

  useEffect(() => {
    if (!token) return;
    const expires = Number(sessionStorage.getItem(EXPIRY_KEY) ?? 0);
    const timer = expires
      ? window.setTimeout(() => void renew(), Math.max(0, expires - Date.now() - REFRESH_LEAD_MS))
      : undefined;
    authApi.me(token).then(setUser).catch(() => undefined);
    return () => window.clearTimeout(timer);
  }, [renew, token]);

  return { token, user, ready, signIn, signOut, signOutEverywhere };
}
