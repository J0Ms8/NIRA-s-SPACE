"use client";

import { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { SidebarNav } from "@/components/SidebarNav";
import niraIsotipo from "@/assets/nira-isotipo.png";

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { isAuthenticated } = useAuth();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  if (pathname === "/auth" && !isAuthenticated) {
    return (
      <div className="min-h-screen bg-[#08090C] nira-nocturnal-canvas text-[#F4F5F7] flex items-center justify-center p-6">
        <main className="w-full max-w-md">{children}</main>
      </div>
    );
  }

  const isChatRoute =
    pathname === "/" || pathname === "/chat" || pathname.startsWith("/chat/");

  return (
    <div className="flex min-h-screen flex-col lg:flex-row bg-[#08090C] text-[#F4F5F7]">
      {/* Compact mobile/tablet top navigation bar */}
      <div className="lg:hidden h-[52px] shrink-0 border-b border-[#252832] bg-[#08090C]/95 px-4 flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <button
            type="button"
            onClick={() => setMobileNavOpen(true)}
            aria-label="Open navigation menu"
            className="rounded-lg border border-[#252832] bg-[#17191F] px-2.5 py-1.5 text-xs font-medium text-[#F4F5F7] hover:border-[#EAB04D]/50 transition-colors"
          >
            Menu
          </button>
          <Link href="/" className="inline-flex items-center gap-2.5 min-w-0">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={niraIsotipo.src}
              width={niraIsotipo.width}
              height={niraIsotipo.height}
              alt="NIRA SPACE isotipo"
              className="h-5 w-auto shrink-0 object-contain"
            />
            <span className="truncate text-xs font-semibold tracking-[0.14em] text-[#F4F5F7] uppercase">
              NIRA SPACE
            </span>
          </Link>
        </div>
      </div>

      <SidebarNav
        open={mobileNavOpen}
        onClose={() => setMobileNavOpen(false)}
      />

      <main
        className={
          isChatRoute
            ? "flex-1 min-w-0 h-[calc(100dvh-52px)] lg:h-screen overflow-hidden flex flex-col"
            : "flex-1 min-w-0 overflow-y-auto p-6 md:p-8"
        }
      >
        {children}
      </main>
    </div>
  );
}
