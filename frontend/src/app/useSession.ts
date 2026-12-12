/**
 * Session state: the bearer token lives in sessionStorage (per tab, cleared on
 * close) together with its expiry, so an expired token is dropped proactively
 * instead of producing a burst of 401s.
 */
import { useCallback, useEffect, useState } from "react";
import type { CurrentUser } from "@/entities";
import { UNAUTHORIZED_EVENT } from "@/shared/api/client";
import { authApi } from "@/features/auth/api";

const TOKEN_KEY = "scalable-media-asset-server-token";
const EXPIRY_KEY = `${TOKEN_KEY}:expires`;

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

export function useSession() {
  const [token, setToken] = useState(storedToken);
  const [user, setUser] = useState<CurrentUser | null>(null);

  const signOut = useCallback(() => {
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(EXPIRY_KEY);
    setToken("");
    setUser(null);
  }, []);

  const signIn = useCallback((value: string, expiresInSeconds: number) => {
    sessionStorage.setItem(TOKEN_KEY, value);
    sessionStorage.setItem(EXPIRY_KEY, String(Date.now() + Math.max(0, expiresInSeconds - 30) * 1000));
    setToken(value);
  }, []);

  useEffect(() => {
    window.addEventListener(UNAUTHORIZED_EVENT, signOut);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, signOut);
  }, [signOut]);

  useEffect(() => {
    if (!token) return;
    const expires = Number(sessionStorage.getItem(EXPIRY_KEY) ?? 0);
    const timer = expires ? window.setTimeout(signOut, Math.max(0, expires - Date.now())) : undefined;
    authApi.me(token).then(setUser).catch(() => undefined);
    return () => window.clearTimeout(timer);
  }, [signOut, token]);

  return { token, user, signIn, signOut };
}
