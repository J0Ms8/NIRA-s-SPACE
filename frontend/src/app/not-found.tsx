import Image from "next/image";
import Link from "next/link";
import niraIsotipo from "@/assets/nira-isotipo.png";

export default function NotFound() {
  return (
    <div className="nira-nocturnal-canvas flex min-h-[75vh] items-center justify-center px-6 py-16">
      <div className="w-full max-w-lg rounded-2xl border border-[#252832] bg-[#17191F] p-8 shadow-2xl">
        <div className="mb-6 flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-[#252832] bg-[#08090C] p-1.5">
            <Image
              src={niraIsotipo}
              alt="NIRA SPACE"
              width={28}
              height={20}
              className="h-auto w-7 object-contain"
            />
          </div>
          <div>
            <p className="text-xs font-semibold uppercase tracking-[0.18em] text-[#EAB04D]">
              404 · Route Not Found
            </p>
            <h1 className="text-xl font-semibold text-[#F4F5F7]">
              Page Not Available
            </h1>
          </div>
        </div>

        <p className="text-sm leading-relaxed text-[#A8ADB7]">
          The requested NIRA SPACE route does not exist or has been moved. Return to
          your workspace or sign in to continue.
        </p>

        <div className="mt-6 flex flex-wrap items-center gap-3">
          <Link
            href="/chat"
            className="nira-gold-cta rounded-xl px-4 py-2 text-sm font-semibold"
          >
            Open Chat Workspace
          </Link>
          <Link
            href="/auth"
            className="rounded-xl border border-[#252832] bg-[#08090C] px-4 py-2 text-sm font-medium text-[#F4F5F7] transition-colors hover:border-[#EAB04D]/50 hover:text-[#FFD27A]"
          >
            Sign In
          </Link>
        </div>
      </div>
    </div>
  );
}
