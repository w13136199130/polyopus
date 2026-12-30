import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  UNAUTHORIZED_EVENT,
  apiFetch,
  resetUnauthorizedLatch,
} from "@/lib/api/client";
import type { LoginResponse, SessionUser } from "@/lib/api/wire";

export type SessionStatus = "loading" | "authed" | "anon";

interface SessionValue {
  status: SessionStatus;
  user: SessionUser | null;
  /** Configured per-file upload limit exposed by /auth/me; null when unknown. */
  maxUploadMb: number | null;
  login: (username: string, password: string, mfaCode?: string) => Promise<void>;
  logout: () => Promise<void>;
  /** Re-read /auth/me after a profile change. */
  refresh: () => Promise<void>;
}

const SessionContext = createContext<SessionValue | null>(null);

async function me(): Promise<{ user: SessionUser; maxUploadMb: number | null } | null> {
  try {
    const data = await apiFetch<{
      user: SessionUser;
      limits?: { maxUploadMb?: number };
    }>("/auth/me", {
      skipUnauthorized: true,
    });
    return {
      user: data.user,
      maxUploadMb: data.limits?.maxUploadMb ?? null,
    };
  } catch {
    // Probe failures (server down) stay anonymous; page APIs surface errors.
    return null;
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<SessionUser | null>(null);
  const [maxUploadMb, setMaxUploadMb] = useState<number | null>(null);
  const [status, setStatus] = useState<SessionStatus>("loading");

  useEffect(() => {
    let alive = true;
    void me().then((found) => {
      if (!alive) return;
      setUser(found?.user ?? null);
      setMaxUploadMb(found?.maxUploadMb ?? null);
      setStatus(found ? "authed" : "anon");
    });

    // single-flight 401 from any API call ends the session here; the shell
    // guard then redirects to /login with the current path as returnTo
    function onUnauthorized() {
      setUser(null);
      setMaxUploadMb(null);
      setStatus("anon");
    }
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => {
      alive = false;
      window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    };
  }, []);

  const login = useCallback(async (username: string, password: string, mfaCode?: string) => {
    const data = await apiFetch<LoginResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify({
        username,
        password,
        ...(mfaCode ? { mfaCode } : {}),
      }),
      skipUnauthorized: true, // a wrong password is a form error, not a logout
    });
    resetUnauthorizedLatch();
    setUser(data.user);
    setMaxUploadMb(data.limits?.maxUploadMb ?? null);
    setStatus("authed");
  }, []);

  const refresh = useCallback(async () => {
    const found = await me();
    if (found) {
      setUser(found.user);
      setMaxUploadMb(found.maxUploadMb);
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      await apiFetch("/auth/logout", { method: "POST", skipUnauthorized: true });
    } finally {
      resetUnauthorizedLatch();
      setUser(null);
      setMaxUploadMb(null);
      setStatus("anon");
    }
  }, []);

  const value = useMemo(
    () => ({ status, user, maxUploadMb, login, logout, refresh }),
    [status, user, maxUploadMb, login, logout, refresh],
  );

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionValue {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("useSession must be used inside <AuthProvider>");
  return ctx;
}
