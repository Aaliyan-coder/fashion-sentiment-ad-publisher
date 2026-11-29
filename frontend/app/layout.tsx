import type { Metadata, Viewport } from "next";
import Link from "next/link";
import "./globals.css";
import Chatbot from "@/components/chatbot";

export const metadata: Metadata = {
  title: "PK Fashion Sentiment",
  description: "What YouTube viewers say about Pakistani clothing brands and products",
};

export const viewport: Viewport = { width: "device-width", initialScale: 1 };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/90 backdrop-blur">
          <nav className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3">
            <Link href="/" className="font-bold text-brand-dark">
              PK Fashion <span className="font-normal text-slate-500">Sentiment</span>
            </Link>
            <div className="flex gap-1 text-sm">
              <Link href="/" className="rounded-lg px-3 py-1.5 hover:bg-slate-100">Brands</Link>
              <Link href="/compare" className="rounded-lg px-3 py-1.5 hover:bg-slate-100">Compare</Link>
              <Link href="/price" className="rounded-lg px-3 py-1.5 hover:bg-slate-100">Price</Link>
              <Link href="/publish" className="rounded-lg px-3 py-1.5 hover:bg-slate-100">Publish ads</Link>
            </div>
          </nav>
        </header>
        <main className="mx-auto max-w-6xl px-4 py-6">{children}</main>
        <Chatbot />
        <footer className="mx-auto max-w-6xl px-4 pb-8 text-xs text-slate-400">
          Data: YouTube Data API v3 comments and brand websites. Sentiment by a multilingual transformer model; aspects by keyword rules.
        </footer>
      </body>
    </html>
  );
}
