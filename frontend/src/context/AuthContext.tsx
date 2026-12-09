"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ACCESS_TOKEN_KEY,
  ApiError,
  clearStoredTokens,
  getStoredTokens,
  niraApi,
  REFRESH_TOKEN_KEY,
  refreshAuthSingleFlight,
  setStoredTokens,
  subscribeAuthEvents,
} from "@/lib/api";
import type { TokenResponse, UserMeResponse } from "@/types/api";

interface AuthContextValue {
  user: UserMeResponse | null;
  accessToken: string | null;
  refreshToken: string | null;
  isAuthenticated: boolean;
  isAdmin: boolean;
  loading: boolean;
  login: (email: string, password: string) => Promise<TokenResponse>;
  register: (email: string, password: string) => Promise<TokenResponse>;
  logout: () => Promise<void>;
  refreshAuth: () => Promise<boolean>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserMeResponse | null>(null);
  const [accessToken, setAccessToken] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  const hydrate = useCallback(async () => {
    const stored = getStoredTokens();
    if (!stored.accessToken && !stored.refreshToken) {
      setUser(null);
      setAccessToken(null);
      setRefreshToken(null);
      setLoading(false);
      return;
    }

    try {
      if (!stored.accessToken && stored.refreshToken) {
        const refreshed = await refreshAuthSingleFlight();
        if (!refreshed) {
          setUser(null);
          setAccessToken(null);
          setRefreshToken(null);
          setLoading(false);
          return;
        }
      }

      const profile = await niraApi.me();
      const latest = getStoredTokens();
      setAccessToken(latest.accessToken);
      setRefreshToken(latest.refreshToken);
      setUser(profile);
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        clearStoredTokens();
        setUser(null);
        setAccessToken(null);
        setRefreshToken(null);
      } else {
        // Preserve tokens across transient 5xx/429/network outages (FE-05)
        const latest = getStoredTokens();
        setAccessToken(latest.accessToken);
        setRefreshToken(latest.refreshToken);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void hydrate();

    const unsubscribe = subscribeAuthEvents((event) => {
      if (event.type === "refreshed" && event.tokens) {
        setAccessToken(event.tokens.access_token);
        setRefreshToken(event.tokens.refresh_token);
      } else if (event.type === "expired") {
        setUser(null);
        setAccessToken(null);
        setRefreshToken(null);
      }
    });

    const handleStorage = (event: StorageEvent) => {
      if (
        event.key !== null &&
        event.key !== ACCESS_TOKEN_KEY &&
        event.key !== REFRESH_TOKEN_KEY
      ) {
        return;
      }
      const latest = getStoredTokens();
      if (!latest.accessToken && !latest.refreshToken) {
        setUser(null);
        setAccessToken(null);
        setRefreshToken(null);
        return;
      }
      setAccessToken(latest.accessToken);
      setRefreshToken(latest.refreshToken);
    };

    window.addEventListener("storage", handleStorage);
    return () => {
      unsubscribe();
      window.removeEventListener("storage", handleStorage);
    };
  }, [hydrate]);

  const login = useCallback(async (email: string, password: string) => {
    const tokens = await niraApi.login(email, password);
    setStoredTokens(tokens.access_token, tokens.refresh_token);
    setAccessToken(tokens.access_token);
    setRefreshToken(tokens.refresh_token);
    const profile = await niraApi.me(tokens.access_token);
    setUser(profile);
    return tokens;
  }, []);

  const register = useCallback(async (email: string, password: string) => {
    const tokens = await niraApi.register(email, password);
    setStoredTokens(tokens.access_token, tokens.refresh_token);
    setAccessToken(tokens.access_token);
    setRefreshToken(tokens.refresh_token);
    const profile = await niraApi.me(tokens.access_token);
    setUser(profile);
    return tokens;
  }, []);

  const logout = useCallback(async () => {
    const stored = getStoredTokens();
    const currentRefresh = stored.refreshToken ?? refreshToken;
    const currentAccess = stored.accessToken ?? accessToken;
    try {
      if (currentRefresh && currentAccess) {
        await niraApi.logout(currentRefresh, currentAccess);
      }
    } catch {
      // Clear local session even if backend session was already revoked
    } finally {
      clearStoredTokens();
      setUser(null);
      setAccessToken(null);
      setRefreshToken(null);
    }
  }, [accessToken, refreshToken]);

  const refreshAuth = useCallback(async (): Promise<boolean> => {
    const tokens = await refreshAuthSingleFlight();
    if (!tokens) {
      setUser(null);
      setAccessToken(null);
      setRefreshToken(null);
      return false;
    }
    try {
      const profile = await niraApi.me(tokens.access_token);
      setAccessToken(tokens.access_token);
      setRefreshToken(tokens.refresh_token);
      setUser(profile);
      return true;
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        clearStoredTokens();
        setUser(null);
        setAccessToken(null);
        setRefreshToken(null);
      }
      return false;
    }
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      accessToken,
      refreshToken,
      isAuthenticated: Boolean(user && accessToken),
      isAdmin: user?.role === "admin",
      loading,
      login,
      register,
      logout,
      refreshAuth,
    }),
    [user, accessToken, refreshToken, loading, login, register, logout, refreshAuth]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside <AuthProvider>");
  }
  return ctx;
}

export function RequireAuth({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, loading } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (!loading && !isAuthenticated) {
      router.replace("/auth");
    }
  }, [loading, isAuthenticated, router]);

  if (loading) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 px-6 py-4 text-sm text-zinc-400">
          Verifying NIRA session...
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 px-6 py-4 text-sm text-zinc-400">
          Redirecting to sign in...
        </div>
      </div>
    );
  }

  return <>{children}</>;
}

export function RequireAdmin({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, isAdmin, loading } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (!loading && !isAuthenticated) {
      router.replace("/auth");
    }
  }, [loading, isAuthenticated, router]);

  if (loading) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 px-6 py-4 text-sm text-zinc-400">
          Verifying administrator privileges...
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return null;
  }

  if (!isAdmin) {
    return (
      <div className="max-w-xl rounded-xl border border-rose-800/70 bg-rose-950/30 p-6 space-y-3">
        <h2 className="text-lg font-semibold text-rose-200">
          Administrator Access Required
        </h2>
        <p className="text-sm text-zinc-300">
          This console is restricted to accounts with the <code className="font-mono text-rose-300">admin</code> role.
        </p>
        <Link
          href="/chat"
          className="inline-block rounded-lg border border-zinc-700 bg-zinc-900 px-4 py-2 text-sm text-zinc-100 hover:bg-zinc-800"
        >
          Return to Chat Workspace
        </Link>
      </div>
    );
  }

  return <>{children}</>;
}
