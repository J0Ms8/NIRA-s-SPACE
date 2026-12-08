"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useAuth } from "@/context/AuthContext";

interface NavItem {
  href: string;
  label: string;
  match?: (pathname: string) => boolean;
}

const workspaceNav: NavItem[] = [
  {
    href: "/chat",
    label: "Chat",
    match: (p) => p === "/" || p === "/chat" || p.startsWith("/chat/"),
  },
  {
    href: "/files",
    label: "Files & Artifacts",
    match: (p) => p === "/files" || p.startsWith("/files/"),
  },
  {
    href: "/usage",
    label: "Technical Usage",
    match: (p) => p === "/usage" || p.startsWith("/usage/"),
  },
  {
    href: "/account",
    label: "Account",
    match: (p) => p === "/account" || p.startsWith("/account/"),
  },
];

const adminNav: NavItem[] = [
  {
    href: "/admin/system",
    label: "System Health",
    match: (p) => p === "/admin/system",
  },
  {
    href: "/admin/models",
    label: "Model Governance",
    match: (p) => p === "/admin/models",
  },
  {
    href: "/admin/users",
    label: "Users & Roles",
    match: (p) => p === "/admin/users",
  },
  {
    href: "/admin/operations",
    label: "Operations & Policies",
    match: (p) => p === "/admin/operations",
  },
];

export function SidebarNav() {
  const pathname = usePathname();
  const router = useRouter();
  const { user, isAuthenticated, isAdmin, logout } = useAuth();

  async function handleSignOut() {
    await logout();
    router.push("/auth");
  }

  return (
    <aside className="w-64 shrink-0 border-r border-zinc-800 bg-zinc-950/95 p-5 flex flex-col justify-between">
      <div className="space-y-6">
        <div>
          <Link href="/" className="flex items-center gap-2.5">
            <span className="h-2.5 w-2.5 rounded-full bg-cyan-400 shadow-[0_0_8px_rgba(34,211,238,0.6)]" />
            <span className="text-sm font-semibold tracking-wider text-zinc-100 uppercase">
              NIRA SPACE
            </span>
          </Link>
          <p className="mt-1 text-xs text-zinc-500">
            Multimodal AI Execution Hub
          </p>
        </div>

        <nav className="space-y-1" aria-label="Workspace">
          <p className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-zinc-500">
            Workspace
          </p>
          {workspaceNav.map((item) => {
            const active = item.match
              ? item.match(pathname)
              : pathname === item.href;
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`flex items-center justify-between rounded-lg px-3 py-2 text-sm transition-colors ${
                  active
                    ? "bg-cyan-950/60 text-cyan-200 border border-cyan-800/50 font-medium"
                    : "text-zinc-300 hover:bg-zinc-900 hover:text-zinc-100 border border-transparent"
                }`}
              >
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        {isAdmin && (
          <nav className="space-y-1" aria-label="Admin Console">
            <p className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-amber-400/80">
              Admin Console
            </p>
            {adminNav.map((item) => {
              const active = item.match
                ? item.match(pathname)
                : pathname === item.href;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`flex items-center justify-between rounded-lg px-3 py-2 text-sm transition-colors ${
                    active
                      ? "bg-amber-950/50 text-amber-200 border border-amber-700/50 font-medium"
                      : "text-zinc-300 hover:bg-zinc-900 hover:text-zinc-100 border border-transparent"
                  }`}
                >
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>
        )}
      </div>

      <div className="space-y-3">
        {isAuthenticated && user ? (
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-3 space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate text-xs font-medium text-zinc-200" title={user.email}>
                {user.email}
              </span>
              <span
                className={`shrink-0 rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${
                  user.role === "admin"
                    ? "border-amber-700/60 bg-amber-950/60 text-amber-300"
                    : "border-cyan-800/60 bg-cyan-950/60 text-cyan-300"
                }`}
              >
                {user.role}
              </span>
            </div>
            <button
              type="button"
              onClick={() => void handleSignOut()}
              className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs font-medium text-zinc-300 hover:bg-zinc-800 hover:text-zinc-100 transition-colors"
            >
              Sign Out
            </button>
          </div>
        ) : (
          <Link
            href="/auth"
            className="block w-full rounded-lg bg-cyan-500 px-3 py-2 text-center text-xs font-semibold text-zinc-950 hover:bg-cyan-400"
          >
            Sign In
          </Link>
        )}
      </div>
    </aside>
  );
}
