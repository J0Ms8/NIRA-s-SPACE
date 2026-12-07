import Link from "next/link";

const navItems = [
  { href: "/", label: "System Console", active: true, badge: "Phase 1" },
  { href: "/auth", label: "Auth & API Keys", active: true, badge: "Phase 1" },
];

const upcomingItems = [
  { label: "NIRA Chat", phase: "Phase 2 / 9" },
  { label: "Model Registry", phase: "Phase 2" },
  { label: "NIRA Prime Agent", phase: "Phase 5" },
  { label: "Multimodal & Docs", phase: "Phase 7–8" },
];

export function SidebarNav() {
  return (
    <aside className="w-64 shrink-0 border-r border-zinc-800 bg-zinc-950/90 p-5 flex flex-col justify-between">
      <div>
        <div className="mb-8">
          <div className="flex items-center gap-2">
            <span className="h-2.5 w-2.5 rounded-full bg-cyan-400" />
            <span className="text-sm font-semibold tracking-wider text-zinc-100 uppercase">
              NIRA SPACE
            </span>
          </div>
          <p className="mt-1 text-xs text-zinc-500">
            Multimodal AI Orchestration Hub
          </p>
        </div>

        <div className="space-y-1">
          <p className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-zinc-500">
            Active Modules
          </p>
          {navItems.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className="flex items-center justify-between rounded-lg px-3 py-2 text-sm text-zinc-200 hover:bg-zinc-900 transition-colors"
            >
              <span>{item.label}</span>
              <span className="rounded bg-cyan-950/70 px-1.5 py-0.5 text-[10px] font-mono text-cyan-300 border border-cyan-800/50">
                {item.badge}
              </span>
            </Link>
          ))}
        </div>

        <div className="mt-8 space-y-1">
          <p className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-zinc-600">
            Scheduled Phases
          </p>
          {upcomingItems.map((item) => (
            <div
              key={item.label}
              className="flex items-center justify-between rounded-lg px-3 py-2 text-sm text-zinc-600 cursor-not-allowed"
            >
              <span>{item.label}</span>
              <span className="text-[10px] font-mono text-zinc-700">{item.phase}</span>
            </div>
          ))}
        </div>
      </div>

      <div className="rounded-lg border border-zinc-800 bg-zinc-900/50 p-3 text-xs text-zinc-400">
        <p className="font-medium text-zinc-300">Telemetry Policy</p>
        <p className="mt-1 text-[11px] text-zinc-500">
          Every value reports its provenance: MEASURED, ESTIMATED, or UNAVAILABLE.
        </p>
      </div>
    </aside>
  );
}
