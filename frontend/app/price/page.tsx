"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { Brand, PriceClusters, useApi } from "@/lib/api";
import { ASPECT_LABELS, formatNum, formatPKR } from "@/lib/format";
import { PriceBandChart, PriceScatter } from "@/components/charts";
import { Empty, ErrorBox, Loading, SentimentBar } from "@/components/ui";

const SMALL_SAMPLE = 30;

function bandRange(min: number, max: number | null): string {
  if (!min) return `under ${formatPKR(max)}`;
  if (max === null) return `${formatPKR(min)} and above`;
  return `${formatPKR(min)} – ${formatPKR(max - 1)}`;
}

/** Plain-language reading of the correlation between log(price) and sentiment score. */
function verdict(r: number | null, n: number): string {
  if (r === null || n < SMALL_SAMPLE) return "Not enough priced comments yet to say how price relates to sentiment.";
  const strength = Math.abs(r) < 0.1 ? null : Math.abs(r) < 0.3 ? "slightly" : Math.abs(r) < 0.5 ? "clearly" : "strongly";
  if (!strength) return "Price makes almost no difference: people are about as positive about cheap items as expensive ones.";
  return r > 0
    ? `Higher-priced items get ${strength} more positive comments.`
    : `Higher-priced items get ${strength} less positive comments: people expect more when they pay more.`;
}

function PriceView() {
  const router = useRouter();
  const params = useSearchParams();
  const brand = params.get("brand") || "";
  const brands = useApi<Brand[]>("/api/brands");
  const data = useApi<PriceClusters>("/api/price-clusters", { brand });

  const setBrand = (slug: string) =>
    router.replace(slug ? `/price?brand=${slug}` : "/price", { scroll: false });

  const d = data.data;
  const bands = d?.bands || [];
  const aspects = Array.from(new Set(bands.flatMap((b) => b.aspects.map((a) => a.aspect))));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Price clusters</h1>
        <p className="text-sm text-slate-500">
          Comments grouped by the item&apos;s price. Does paying more make people happier?
        </p>
      </div>

      {brands.error && <ErrorBox error={brands.error} />}
      <div className="flex flex-wrap gap-2">
        <button onClick={() => setBrand("")}
                className={`chip ${!brand ? "border-brand bg-brand text-white" : "border-slate-300 bg-white hover:bg-slate-100"}`}>
          All brands
        </button>
        {(brands.data || []).map((b) => (
          <button key={b.slug} onClick={() => setBrand(b.slug)}
                  className={`chip ${brand === b.slug ? "border-brand bg-brand text-white" : "border-slate-300 bg-white hover:bg-slate-100"}`}>
            {b.name}
          </button>
        ))}
      </div>

      {data.loading && <Loading />}
      {data.error && <ErrorBox error={data.error} />}

      {d && (d.total_priced_comments === 0 ? (
        <Empty>No comments with a known price for this selection yet.</Empty>
      ) : (
        <>
          <section className="card">
            <h2 className="section-title">What the data says</h2>
            <p className="text-lg font-semibold">{verdict(d.correlation.r, d.correlation.n)}</p>
            <p className="mt-1 text-xs text-slate-500">
              Based on {formatNum(d.total_priced_comments)} comments from {formatNum(d.videos.length)} videos with a known price
              {d.correlation.r !== null && <> · correlation r = {d.correlation.r}</>}.
              Price comes from the brand website, or from the price mentioned in the video title/description.
            </p>
          </section>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {bands.map((b) => (
              <div key={b.key} className={`card ${b.total === 0 ? "opacity-50" : ""}`}>
                <div className="flex items-baseline justify-between gap-2">
                  <h3 className="text-lg font-semibold">{b.label}</h3>
                  <span className="text-xs text-slate-500">{b.share}%</span>
                </div>
                <div className="text-xs text-slate-500">{bandRange(b.min_pkr, b.max_pkr)}</div>
                <div className="mt-3 text-2xl font-bold">{formatNum(b.total)}</div>
                <div className="text-xs text-slate-500">
                  comments · {b.videos} videos · {b.brands} brands
                </div>
                <div className="mt-3"><SentimentBar percent={b.percent} showLabels /></div>
                <div className="mt-2 text-xs text-slate-500">
                  Avg score {b.avg_score != null ? b.avg_score.toFixed(2) : "—"}
                  {b.median_price != null && <> · median {formatPKR(b.median_price)}</>}
                </div>
                {b.total > 0 && b.total < SMALL_SAMPLE && (
                  <div className="mt-2 text-xs font-medium text-amber-600">Small sample: treat with care</div>
                )}
              </div>
            ))}
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <section className="card">
              <h2 className="section-title">Sentiment by price band</h2>
              <PriceBandChart bands={bands} />
            </section>
            <section className="card">
              <h2 className="section-title">Each video: price vs % positive</h2>
              <PriceScatter videos={d.videos} />
              <p className="text-xs text-slate-500">Bigger dot = more comments. Hover for the video.</p>
            </section>
          </div>

          {aspects.length > 0 && (
            <section className="card overflow-x-auto">
              <h2 className="section-title">Topics: % positive per price band (mentions)</h2>
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                    <th className="py-2 pr-3">Topic</th>
                    {bands.map((b) => <th key={b.key} className="py-2 pr-3">{b.label}</th>)}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {aspects.map((a) => (
                    <tr key={a}>
                      <td className="py-2 pr-3 font-medium">{ASPECT_LABELS[a] || a}</td>
                      {bands.map((b) => {
                        const x = b.aspects.find((y) => y.aspect === a);
                        return (
                          <td key={b.key} className="py-2 pr-3 tabular-nums">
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

          <section className="card overflow-x-auto">
            <h2 className="section-title">Priced videos</h2>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                  <th className="py-2 pr-3">Video</th>
                  <th className="py-2 pr-3">Brand</th>
                  <th className="py-2 pr-3 text-right">Price</th>
                  <th className="py-2 pr-3 text-right">Comments</th>
                  <th className="py-2 pr-3 text-right">% positive</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {[...d.videos].sort((a, b) => b.comments - a.comments).map((v) => (
                  <tr key={v.video_id}>
                    <td className="max-w-md py-2 pr-3">
                      <a href={`https://www.youtube.com/watch?v=${v.video_id}`} target="_blank" rel="noreferrer"
                         className="line-clamp-1 hover:underline">{v.title}</a>
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap">{v.brand}</td>
                    <td className="py-2 pr-3 text-right tabular-nums whitespace-nowrap">{formatPKR(v.price)}</td>
                    <td className="py-2 pr-3 text-right tabular-nums">{formatNum(v.comments)}</td>
                    <td className="py-2 pr-3 text-right tabular-nums">{v.pct_positive}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        </>
      ))}
    </div>
  );
}

export default function PricePage() {
  return (
    <Suspense fallback={<Loading />}>
      <PriceView />
    </Suspense>
  );
}
