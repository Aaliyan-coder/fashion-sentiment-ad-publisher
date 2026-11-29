"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { Brand, CompareEntry, useApi } from "@/lib/api";
import { ASPECT_LABELS, SERIES_COLORS, formatNum, formatPKR } from "@/lib/format";
import { CompareSentimentChart, CompareTrendChart } from "@/components/charts";
import { Empty, ErrorBox, Loading, SentimentBar, StatCard } from "@/components/ui";

function CompareView() {
  const router = useRouter();
  const params = useSearchParams();
  const selected = (params.get("brands") || "").split(",").filter(Boolean);
  const brands = useApi<Brand[]>("/api/brands");
  const compare = useApi<CompareEntry[]>(selected.length >= 2 ? "/api/compare" : null, { brands: selected.join(",") });

  const toggle = (slug: string) => {
    const next = selected.includes(slug) ? selected.filter((s) => s !== slug)
               : selected.length < 4 ? [...selected, slug] : selected;
    router.replace(next.length ? `/compare?brands=${next.join(",")}` : "/compare", { scroll: false });
  };

  const entries = compare.data || [];
  const aspects = Array.from(new Set(entries.flatMap((e) => e.aspects.map((a) => a.aspect))));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Compare brands</h1>
        <p className="text-sm text-slate-500">Choose 2 to 4 brands.</p>
      </div>

      {brands.error && <ErrorBox error={brands.error} />}
      <div className="flex flex-wrap gap-2">
        {(brands.data || []).map((b) => {
          const idx = selected.indexOf(b.slug);
          const on = idx >= 0;
          return (
            <button key={b.slug} onClick={() => toggle(b.slug)}
                    disabled={!on && selected.length >= 4}
                    className={`chip disabled:opacity-40 ${on ? "text-white" : "border-slate-300 bg-white hover:bg-slate-100"}`}
                    style={on ? { backgroundColor: SERIES_COLORS[idx], borderColor: SERIES_COLORS[idx] } : undefined}>
              {b.name}
            </button>
          );
        })}
      </div>

      {selected.length < 2 && <Empty>Select at least two brands above.</Empty>}
      {compare.loading && <Loading />}
      {compare.error && <ErrorBox error={compare.error} />}

      {entries.length >= 2 && (
        <>
          <div className={`grid gap-3 sm:grid-cols-2 ${entries.length > 2 ? "lg:grid-cols-4" : ""}`}>
            {entries.map((e, i) => (
              <div key={e.brand.slug} className="card border-t-4" style={{ borderTopColor: SERIES_COLORS[i] }}>
                <Link href={`/brand/${e.brand.slug}`} className="text-lg font-semibold hover:underline">{e.brand.name}</Link>
                <div className="mt-2 grid grid-cols-2 gap-2">
                  <StatCard label="Comments" value={formatNum(e.summary.total_comments)} />
                  <StatCard label="Avg score" value={e.summary.avg_score != null ? e.summary.avg_score.toFixed(2) : "—"} />
                </div>
                <div className="mt-3"><SentimentBar percent={e.summary.percent} showLabels /></div>
                <h3 className="mt-4 text-xs font-semibold uppercase text-slate-500">Most discussed items</h3>
                <ul className="mt-1 space-y-2">
                  {e.top_items.map((it) => (
                    <li key={it.id}>
                      <Link href={`/brand/${e.brand.slug}/item/${it.id}`} className="block text-sm hover:underline">
                        <span className="line-clamp-1">{it.name}</span>
                        <span className="text-xs text-slate-500">
                          {formatNum(it.total_comments)} comments · {formatPKR(it.price_pkr)}
                        </span>
                      </Link>
                      <SentimentBar percent={it.percent} height={5} />
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <section className="card">
              <h2 className="section-title">Sentiment share</h2>
              <CompareSentimentChart entries={entries} />
            </section>
            <section className="card">
              <h2 className="section-title">% positive by month</h2>
              <CompareTrendChart entries={entries} />
            </section>
          </div>

          {aspects.length > 0 && (
            <section className="card overflow-x-auto">
              <h2 className="section-title">Aspects: % positive (mentions)</h2>
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                    <th className="py-2 pr-3">Aspect</th>
                    {entries.map((e, i) => (
                      <th key={e.brand.slug} className="py-2 pr-3" style={{ color: SERIES_COLORS[i] }}>{e.brand.name}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {aspects.map((a) => (
                    <tr key={a}>
                      <td className="py-2 pr-3 font-medium">{ASPECT_LABELS[a] || a}</td>
                      {entries.map((e) => {
                        const x = e.aspects.find((y) => y.aspect === a);
                        return (
                          <td key={e.brand.slug} className="py-2 pr-3 tabular-nums">
                            {x ? <>{x.percent.positive}% <span className="text-xs text-slate-400">({formatNum(x.total)})</span></> : "—"}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}
        </>
      )}
    </div>
  );
}

export default function ComparePage() {
  return (
    <Suspense fallback={<Loading />}>
      <CompareView />
    </Suspense>
  );
}
