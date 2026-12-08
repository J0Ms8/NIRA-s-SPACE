"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";

export default function AuthPage() {
  const router = useRouter();
  const { login, register, isAuthenticated, loading } = useAuth();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!loading && isAuthenticated) {
      router.replace("/");
    }
  }, [loading, isAuthenticated, router]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setSubmitting(true);
    try {
      if (mode === "register") {
        await register(email, password);
      } else {
        await login(email, password);
      }
      router.replace("/");
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorMsg(err.detail);
      } else {
        setErrorMsg(err instanceof Error ? err.message : "Authentication failed");
      }
    } finally {
      setSubmitting(false);
    }
  }

  if (loading || isAuthenticated) {
    return (
      <div className="rounded-2xl border border-zinc-800 bg-zinc-900/60 p-8 text-center text-sm text-zinc-400">
        {loading ? "Checking active session..." : "Signed in. Redirecting to workspace..."}
      </div>
    );
  }

  return (
    <div className="rounded-2xl border border-zinc-800 bg-zinc-900/70 p-7 shadow-2xl space-y-6">
      <div className="space-y-1.5">
        <div className="flex items-center gap-2">
          <span className="h-2.5 w-2.5 rounded-full bg-cyan-400 shadow-[0_0_8px_rgba(34,211,238,0.6)]" />
          <span className="text-xs font-semibold uppercase tracking-widest text-cyan-300">
            NIRA SPACE
          </span>
        </div>
        <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
          {mode === "login" ? "Sign in to your workspace" : "Create your account"}
        </h1>
        <p className="text-sm text-zinc-400">
          Persistent JWT sessions with automatic refresh rotation.
        </p>
      </div>

      <div className="grid grid-cols-2 gap-2 rounded-xl bg-zinc-950 p-1 border border-zinc-800">
        <button
          type="button"
          onClick={() => {
            setMode("login");
            setErrorMsg(null);
          }}
          className={`rounded-lg py-2 text-sm font-medium transition-colors ${
            mode === "login"
              ? "bg-cyan-500 text-zinc-950"
              : "text-zinc-400 hover:text-zinc-200"
          }`}
        >
          Login
        </button>
        <button
          type="button"
          onClick={() => {
            setMode("register");
            setErrorMsg(null);
          }}
          className={`rounded-lg py-2 text-sm font-medium transition-colors ${
            mode === "register"
              ? "bg-cyan-500 text-zinc-950"
              : "text-zinc-400 hover:text-zinc-200"
          }`}
        >
          Register
        </button>
      </div>

      {errorMsg && (
        <div className="rounded-xl border border-rose-800/70 bg-rose-950/40 p-3 text-sm text-rose-200">
          {errorMsg}
        </div>
      )}

      <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
        <div>
          <label htmlFor="auth-email" className="block text-xs uppercase tracking-wider text-zinc-400">
            Email
          </label>
          <input
            id="auth-email"
            type="email"
            required
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="mt-1.5 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2.5 text-sm text-zinc-100 placeholder:text-zinc-600 focus:border-cyan-500 focus:outline-none"
            placeholder="architect@example.com"
          />
        </div>

        <div>
          <label htmlFor="auth-password" className="block text-xs uppercase tracking-wider text-zinc-400">
            Password
          </label>
          <input
            id="auth-password"
            type="password"
            required
            minLength={mode === "register" ? 8 : 1}
            autoComplete={mode === "register" ? "new-password" : "current-password"}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="mt-1.5 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2.5 text-sm text-zinc-100 placeholder:text-zinc-600 focus:border-cyan-500 focus:outline-none"
            placeholder={mode === "register" ? "Minimum 8 characters" : "Enter your password"}
          />
        </div>

        <button
          type="submit"
          disabled={submitting}
          className="w-full rounded-lg bg-cyan-500 px-4 py-2.5 text-sm font-semibold text-zinc-950 hover:bg-cyan-400 disabled:opacity-50 transition-colors"
        >
          {submitting
            ? mode === "register"
              ? "Creating Account..."
              : "Signing In..."
            : mode === "register"
              ? "Create Account"
              : "Sign In"}
        </button>
      </form>
    </div>
  );
}
