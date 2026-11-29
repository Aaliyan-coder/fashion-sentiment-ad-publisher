"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { Brand, useApi } from "@/lib/api";
import { formatNum } from "@/lib/format";
import { Empty, ErrorBox, Loading, SentimentBar } from "@/components/ui";

export default function HomePage() {
  const { data, error, loading } = useApi<Brand[]>("/api/brands");
  const [query, setQuery] = useState("");
  const brands = useMemo(
    () => (data || []).filter((b) => b.name.toLowerCase().includes(query.toLowerCase())),
    [data, query],
  );

  return (
    <div>
      <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold">Pick a brand</h1>
          <p className="text-sm text-slate-500">
            Sentiment of YouTube comments about Pakistani clothing brands, by product.
          </p>
        </div>
        <input className="input sm:max-w-xs" placeholder="Search brands…" value={query}
               onChange={(e) => setQuery(e.target.value)} />
      </div>

      {loading && <Loading />}
      {error && <ErrorBox error={error} />}
      {data && brands.length === 0 && <Empty>No brands match “{query}”.</Empty>}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {brands.map((b) => (
          <Link key={b.slug} href={`/brand/${b.slug}`}
                className="card transition hover:-translate-y-0.5 hover:border-brand hover:shadow-md">
            <div className="flex items-baseline justify-between gap-2">
              <h2 className="text-lg font-semibold">{b.name}</h2>
              <span className="text-xs text-slate-500">{b.item_count} items</span>
            </div>
            <div className="mt-1 text-sm text-slate-500">
              {b.total_comments ? `${formatNum(b.total_comments)} comments · ${formatNum(b.video_count)} videos`
                                : "No comments collected yet"}
            </div>
            <div className="mt-3">
              <SentimentBar percent={b.percent} showLabels={b.total_comments > 0} />
            </div>
          </Link>
        ))}
      </div>
    </div>
  );
}
