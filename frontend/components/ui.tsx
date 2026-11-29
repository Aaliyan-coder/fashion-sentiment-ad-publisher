"use client";

import { ReactNode } from "react";
import { Percent } from "@/lib/api";
import { SENTIMENT_COLORS } from "@/lib/format";

export function StatCard({ label, value, hint, accent }: { label: string; value: ReactNode; hint?: ReactNode; accent?: string }) {
  return (
    <div className="card">
      <div className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-2xl font-bold" style={accent ? { color: accent } : undefined}>
        {value}
      </div>
      {hint && <div className="mt-0.5 text-xs text-slate-500">{hint}</div>}
    </div>
  );
}

/** Horizontal 100% stacked bar: positive / neutral / negative. */
export function SentimentBar({ percent, height = 8, showLabels = false }: { percent: Percent; height?: number; showLabels?: boolean }) {
  const total = percent.positive + percent.neutral + percent.negative;
  return (
    <div>
      <div className="flex w-full overflow-hidden rounded-full bg-slate-100" style={{ height }}>
        {total > 0 &&
          (["positive", "neutral", "negative"] as const).map((s) => (
            <div
              key={s}
              title={`${s}: ${percent[s]}%`}
              style={{ width: `${percent[s]}%`, backgroundColor: SENTIMENT_COLORS[s] }}
            />
          ))}
      </div>
      {showLabels && (
        <div className="mt-1 flex justify-between text-xs text-slate-500">
          <span style={{ color: SENTIMENT_COLORS.positive }}>{percent.positive}% pos</span>
          <span>{percent.neutral}% neu</span>
          <span style={{ color: SENTIMENT_COLORS.negative }}>{percent.negative}% neg</span>
        </div>
      )}
    </div>
  );
}

export function SentimentBadge({ value }: { value?: string | null }) {
  if (!value) return <span className="text-xs text-slate-400">unscored</span>;
  const color = SENTIMENT_COLORS[value as keyof typeof SENTIMENT_COLORS] || "#64748b";
  return (
    <span className="rounded-full px-2 py-0.5 text-xs font-semibold" style={{ color, backgroundColor: color + "1a" }}>
      {value}
    </span>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 py-10 text-sm text-slate-500">
      <span className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-brand" />
      {label}
    </div>
  );
}

export function ErrorBox({ error }: { error: string }) {
  return (
    <div className="card border-red-200 bg-red-50 text-sm text-red-700">
      Could not load data: {error}. Is the API running at <code>NEXT_PUBLIC_API_URL</code>?
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="py-8 text-center text-sm text-slate-500">{children}</div>;
}
