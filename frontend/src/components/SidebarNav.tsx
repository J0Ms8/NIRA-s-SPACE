"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import niraIsotipo from "@/assets/nira-isotipo.png";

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

interface SidebarNavProps {
  open?: boolean;
  onClose?: () => void;
}

export function SidebarNav({ open = false, onClose }: SidebarNavProps) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, isAuthenticated, isAdmin, logout } = useAuth();

  async function handleSignOut() {
    await logout();
    onClose?.();
    router.push("/auth");
  }

  const sidebarContent = (
    <>
      <div className="space-y-6">
        <div className="flex items-start justify-between gap-2">
          <div>
            <Link
              href="/"
              onClick={() => onClose?.()}
              className="inline-flex items-center gap-3 rounded-lg p-1.5 -ml-1.5 focus-visible:outline-2 focus-visible:outline-[#FFD27A]"
            >
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={niraIsotipo.src}
                width={niraIsotipo.width}
                height={niraIsotipo.height}
                alt="NIRA SPACE isotipo"
                className="h-6 w-auto shrink-0 object-contain"
              />
              <span className="text-sm font-semibold tracking-[0.14em] text-[#F4F5F7] uppercase">
                NIRA SPACE
              </span>
            </Link>
            <p className="mt-1 text-xs text-[#A8ADB7]">
              Multimodal AI Execution Hub
            </p>
          </div>

          {onClose && (
            <button
              type="button"
              onClick={onClose}
              aria-label="Close navigation menu"
              className="lg:hidden rounded-lg border border-[#252832] bg-[#17191F] px-2 py-1 text-xs text-[#A8ADB7] hover:text-[#F4F5F7]"
            >
              ×
            </button>
          )}
        </div>

        <nav className="space-y-1" aria-label="Workspace">
          <p className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-[#A8ADB7]/80">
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
                onClick={() => onClose?.()}
                className={`flex items-center justify-between rounded-lg px-3 py-2 text-sm transition-colors ${
                  active
                    ? "bg-[#252832] text-[#FFD27A] border border-[#EAB04D]/45 font-medium shadow-[inset_2px_0_0_#EAB04D]"
                    : "text-[#A8ADB7] hover:bg-[#17191F] hover:text-[#F4F5F7] border border-transparent"
                }`}
              >
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        {isAdmin && (
          <nav className="space-y-1" aria-label="Admin Console">
            <p className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-[#EAB04D]">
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
                  onClick={() => onClose?.()}
                  className={`flex items-center justify-between rounded-lg px-3 py-2 text-sm transition-colors ${
                    active
                      ? "bg-[#17191F] text-[#FFD27A] border border-[#EAB04D]/45 font-medium shadow-[inset_2px_0_0_#EAB04D]"
                      : "text-[#A8ADB7] hover:bg-[#17191F] hover:text-[#F4F5F7] border border-transparent"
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
          <div className="rounded-xl border border-[#252832] bg-[#17191F] p-3 space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <span
                className="truncate text-xs font-medium text-[#F4F5F7]"
                title={user.email}
              >
                {user.email}
              </span>
              <span
                className={`shrink-0 rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${
                  user.role === "admin"
                    ? "border-[#EAB04D]/50 bg-[#EAB04D]/15 text-[#FFD27A]"
                    : "border-[#252832] bg-[#252832] text-[#A8ADB7]"
                }`}
              >
                {user.role}
              </span>
            </div>
            <button
              type="button"
              onClick={() => void handleSignOut()}
              className="w-full rounded-lg border border-[#252832] bg-[#08090C] px-3 py-1.5 text-xs font-medium text-[#A8ADB7] hover:bg-[#252832] hover:text-[#F4F5F7] transition-colors"
            >
              Sign Out
            </button>
          </div>
        ) : (
          <Link
            href="/auth"
            onClick={() => onClose?.()}
            className="nira-gold-cta block w-full rounded-lg px-3 py-2 text-center text-xs font-semibold"
          >
            Sign In
          </Link>
        )}
      </div>
    </>
  );

  return (
    <>
      <aside className="hidden lg:flex w-64 shrink-0 border-r border-[#252832] bg-[#08090C] p-5 flex-col justify-between">
        {sidebarContent}
      </aside>

      {open && (
        <div className="fixed inset-0 z-50 lg:hidden flex">
          <button
            type="button"
            aria-label="Close navigation backdrop"
            onClick={onClose}
            className="fixed inset-0 bg-black/70 backdrop-blur-xs"
          />
          <aside className="relative z-10 w-72 max-w-[85vw] h-full border-r border-[#252832] bg-[#08090C] p-5 flex flex-col justify-between shadow-2xl overflow-y-auto">
            {sidebarContent}
          </aside>
        </div>
      )}
    </>
  );
}
