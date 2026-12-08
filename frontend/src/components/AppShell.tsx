"use client";

import { usePathname } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { SidebarNav } from "@/components/SidebarNav";

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { isAuthenticated } = useAuth();

  if (pathname === "/auth" && !isAuthenticated) {
    return (
      <div className="min-h-screen bg-zinc-950 text-zinc-100 flex items-center justify-center p-6">
        <main className="w-full max-w-md">{children}</main>
      </div>
    );
  }

  const isChatRoute = pathname === "/" || pathname === "/chat" || pathname.startsWith("/chat/");

  return (
    <div className="flex min-h-screen bg-zinc-950 text-zinc-100">
      <SidebarNav />
      <main
        className={
          isChatRoute
            ? "flex-1 min-w-0 h-screen overflow-hidden flex flex-col"
            : "flex-1 min-w-0 overflow-y-auto p-6 md:p-8"
        }
      >
        {children}
      </main>
    </div>
  );
}
