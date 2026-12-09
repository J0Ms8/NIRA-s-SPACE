import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";
import { AuthProvider } from "@/context/AuthContext";
import { AppShell } from "@/components/AppShell";

export const dynamic = "force-dynamic";

const ibmPlexSans = localFont({
  src: [
    {
      path: "../assets/fonts/ibm-plex-sans-latin.woff2",
      weight: "100 700",
      style: "normal",
    },
    {
      path: "../assets/fonts/ibm-plex-sans-latin-ext.woff2",
      weight: "100 700",
      style: "normal",
    },
  ],
  variable: "--font-ibm-plex-sans",
  display: "swap",
});

export const metadata: Metadata = {
  title: "NIRA SPACE — AI Hub & Inference Platform",
  description: "Multimodal Multi-Model AI Hub & Intelligent Inference Platform",
};

function resolveRuntimeApiBaseUrl(): string {
  const explicitRuntime = process.env.NIRA_PUBLIC_API_URL?.trim() ?? "";
  if (explicitRuntime) {
    return explicitRuntime.replace(/\/+$/, "");
  }
  const envPublic = (process.env.NEXT_PUBLIC_API_BASE_URL?.trim() ?? "").replace(/\/+$/, "");
  if (!envPublic) {
    return "";
  }
  if (
    process.env.NODE_ENV === "production" &&
    /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i.test(envPublic)
  ) {
    return "";
  }
  return envPublic;
}

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const runtimeConfigScript = `window.__NIRA_CONFIG__ = ${JSON.stringify({
    apiBaseUrl: resolveRuntimeApiBaseUrl(),
  }).replace(/</g, "\\u003c")};`;

  return (
    <html lang="en" className={`dark ${ibmPlexSans.variable}`}>
      <head>
        <script dangerouslySetInnerHTML={{ __html: runtimeConfigScript }} />
      </head>
      <body className="min-h-screen bg-[#08090C] text-[#F4F5F7] font-sans antialiased selection:bg-[#EAB04D]/25 selection:text-[#FFD27A]">
        <AuthProvider>
          <AppShell>{children}</AppShell>
        </AuthProvider>
      </body>
    </html>
  );
}
