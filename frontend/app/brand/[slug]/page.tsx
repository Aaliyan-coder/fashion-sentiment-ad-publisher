"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { BrandRef, Item, useApi } from "@/lib/api";
import { formatNum, formatPKR, titleCase } from "@/lib/format";
import { Empty, ErrorBox, Loading, SentimentBar } from "@/components/ui";

interface ItemsResponse {
  brand: BrandRef;
  items: Item[];
}

export default function BrandPage() {
  const { slug } = useParams<{ slug: string }>();
  const [category, setCategory] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [includeEmpty, setIncludeEmpty] = useState(false);

  useEffect(() => {
    const t = setTimeout(() => setSearch(searchInput.trim()), 300);
    return () => clearTimeout(t);
  }, [searchInput]);

  const cats = useApi<{ category: string; items: number; total_comments: number }[]>(`/api/brands/${slug}/categories`);
  const { data, error, loading } = useApi<ItemsResponse>(`/api/brands/${slug}/items`, {
    category, search, include_empty: includeEmpty || undefined,
  });

  return (
    <div>
      <div className="mb-1 text-sm text-slate-500">
        <Link href="/" className="hover:underline">Brands</Link> ›
      </div>
      <div className="mb-5 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold">{data?.brand.name || "…"}</h1>
          <p className="text-sm text-slate-500">Pick an item to see what people say about it.</p>
        </div>
        <Link href={`/brand/${slug}/item/all`} className="btn self-start border-brand text-brand-dark sm:self-auto">
          Whole-brand overview →
        </Link>
      </div>

      <div className="mb-4 flex flex-col gap-3">
        <input className="input sm:max-w-sm" placeholder="Search items…" value={searchInput}
               onChange={(e) => setSearchInput(e.target.value)} />
        <div className="flex flex-wrap gap-2">
          {[{ category: "", items: 0, total_comments: 0 }, ...(cats.data || [])].map((c) => (
            <button key={c.category || "all"} onClick={() => setCategory(c.category)}
                    className={`chip ${category === c.category ? "border-brand bg-brand text-white" : "border-slate-300 bg-white hover:bg-slate-100"}`}>
              {c.category ? titleCase(c.category) : "All categories"}
            </button>
          ))}
          <label className="ml-auto flex items-center gap-2 text-xs text-slate-500">
            <input type="checkbox" checked={includeEmpty} onChange={(e) => setIncludeEmpty(e.target.checked)} />
            show catalog items with no comments
          </label>
        </div>
      </div>

      {loading && !data && <Loading />}
      {error && <ErrorBox error={error} />}
      {data && data.items.length === 0 && (
        <Empty>No items yet. Run the collector and matcher, or tick “show catalog items with no comments”.</Empty>
      )}

      <ul className={`grid gap-3 md:grid-cols-2 ${loading ? "opacity-60" : ""}`}>
        {data?.items.map((it) => (
          <li key={it.id}>
            <Link href={`/brand/${slug}/item/${it.id}`}
                  className="card block transition hover:border-brand hover:shadow-md">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="font-medium leading-snug">{it.name}</div>
                  <div className="mt-1 flex flex-wrap gap-2 text-xs text-slate-500">
                    <span className="rounded bg-slate-100 px-1.5 py-0.5">{titleCase(it.category)}</span>
                    {it.is_general && <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-700">category-level</span>}
                  </div>
                </div>
                <div className="flex-none text-right">
                  <div className="font-semibold">{formatPKR(it.price_pkr ?? it.video_price_pkr)}</div>
                  {it.price_source && <div className="text-[11px] text-slate-400">{it.price_source}</div>}
                </div>
              </div>
              <div className="mt-3 flex items-center gap-3">
                <div className="flex-1"><SentimentBar percent={it.percent} /></div>
                <span className="text-xs text-slate-500">{formatNum(it.total_comments)} comments</span>
              </div>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
