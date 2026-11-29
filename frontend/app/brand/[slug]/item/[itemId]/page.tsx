"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { SummaryResponse, useApi } from "@/lib/api";
import { LANGUAGE_LABELS, SENTIMENT_COLORS, formatDate, formatNum, formatPKR, titleCase } from "@/lib/format";
import { AspectChart, SentimentPie, TrendChart } from "@/components/charts";
import { CommentTable, TopComments, VideoList } from "@/components/comments";
import { ErrorBox, Loading, SentimentBar, StatCard } from "@/components/ui";

export default function ItemPage() {
  const { slug, itemId } = useParams<{ slug: string; itemId: string }>();
  const productId = itemId === "all" ? undefined : Number(itemId);
  const { data, error, loading } = useApi<SummaryResponse>("/api/summary", { brand: slug, product_id: productId });

  if (loading) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!data) return null;
  const { summary: s, item } = data;
  const price = item ? item.price_pkr ?? item.video_price_pkr : null;

  return (
    <div className="space-y-6">
      <div>
        <div className="mb-1 text-sm text-slate-500">
          <Link href="/" className="hover:underline">Brands</Link> ›{" "}
          <Link href={`/brand/${slug}`} className="hover:underline">{data.brand.name}</Link> ›
        </div>
        <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h1 className="text-2xl font-bold">{item ? item.name : `${data.brand.name} — all items`}</h1>
            {item && (
              <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-slate-500">
                <span className="rounded bg-slate-100 px-1.5 py-0.5">{titleCase(item.category)}</span>
                {item.is_general && <span>Videos about this category with no specific product identified</span>}
                {item.url && (
                  <a href={item.url} target="_blank" rel="noreferrer" className="text-brand hover:underline">
                    product page ↗
                  </a>
                )}
              </div>
            )}
          </div>
          {item && (
            <div className="text-left sm:text-right">
              <div className="text-2xl font-bold">{formatPKR(price)}</div>
              <div className="text-xs text-slate-500">
                {item.price_pkr != null ? "price from brand website" : item.video_price_pkr != null ? "median price mentioned in videos" : "price unknown"}
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <StatCard label="Comments" value={formatNum(s.total_comments)}
                  hint={`${formatNum(s.scored_comments)} scored · ${formatNum(s.replies)} replies`} />
        <StatCard label="Positive" value={`${s.percent.positive}%`} accent={SENTIMENT_COLORS.positive}
                  hint={`${formatNum(s.positive)} comments`} />
        <StatCard label="Negative" value={`${s.percent.negative}%`} accent={SENTIMENT_COLORS.negative}
                  hint={`${formatNum(s.negative)} comments`} />
        <StatCard label="Avg score" value={s.avg_score != null ? s.avg_score.toFixed(2) : "—"}
                  hint="0 = very negative · 1 = very positive" />
        <StatCard label="Videos" value={formatNum(s.video_count)}
                  hint={s.last_comment_at ? `latest comment ${formatDate(s.last_comment_at)}` : undefined} />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <section className="card">
          <h2 className="section-title">Sentiment breakdown</h2>
          <SentimentPie summary={s} />
          <div className="mt-2 space-y-1 text-xs text-slate-500">
            {Object.entries(s.languages).filter(([, n]) => n > 0).map(([lang, n]) => (
              <div key={lang} className="flex justify-between">
                <span>{LANGUAGE_LABELS[lang]}</span><span>{formatNum(n)}</span>
              </div>
            ))}
          </div>
        </section>
        <section className="card lg:col-span-2">
          <h2 className="section-title">Sentiment over time (monthly)</h2>
          <TrendChart trend={data.trend} />
        </section>
      </div>

      <section className="card">
        <h2 className="section-title">What people talk about</h2>
        <AspectChart aspects={data.aspects} />
        {data.aspects.length > 0 && (
          <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
            {data.aspects.map((a) => (
              <div key={a.aspect} className="text-xs">
                <div className="mb-1 flex justify-between text-slate-600">
                  <span>{titleCase(a.aspect)}</span><span>{formatNum(a.total)}</span>
                </div>
                <SentimentBar percent={a.percent} height={6} />
              </div>
            ))}
          </div>
        )}
      </section>

      <div className="grid gap-4 lg:grid-cols-2">
        <section className="card">
          <h2 className="section-title" style={{ color: SENTIMENT_COLORS.positive }}>Top positive comments</h2>
          <TopComments brand={slug} productId={productId} sentiment="positive" />
        </section>
        <section className="card">
          <h2 className="section-title" style={{ color: SENTIMENT_COLORS.negative }}>Top negative comments</h2>
          <TopComments brand={slug} productId={productId} sentiment="negative" />
        </section>
      </div>

      <section className="card">
        <h2 className="section-title">Source videos</h2>
        <VideoList brand={slug} productId={productId} />
      </section>

      <section className="card">
        <h2 className="section-title">All comments</h2>
        <CommentTable key={`${slug}-${itemId}`} brand={slug} productId={productId} />
      </section>
    </div>
  );
}
