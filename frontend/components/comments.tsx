"use client";

import { useEffect, useState } from "react";
import { Comment, CommentPage, Sentiment, Video, useApi } from "@/lib/api";
import { ASPECT_LABELS, LANGUAGE_LABELS, formatDate, formatNum, formatPKR } from "@/lib/format";
import { Empty, ErrorBox, Loading, SentimentBadge } from "./ui";

function CommentText({ text }: { text: string }) {
  return (
    <p dir="auto" className="urdu-safe whitespace-pre-line break-words text-sm leading-relaxed">
      {text}
    </p>
  );
}

function Meta({ c }: { c: Comment }) {
  return (
    <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-500">
      <span>{c.author || "anonymous"}</span>
      <span>👍 {formatNum(c.like_count)}</span>
      <span>{formatDate(c.published_at)}</span>
      {c.language && <span>{LANGUAGE_LABELS[c.language] || c.language}</span>}
      {(c.aspects || []).map((a) => (
        <span key={a} className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">
          {ASPECT_LABELS[a] || a}
        </span>
      ))}
      <a className="text-brand hover:underline" target="_blank" rel="noreferrer"
         href={`https://www.youtube.com/watch?v=${c.video_id}&lc=${c.comment_id}`}>
        view on YouTube
      </a>
    </div>
  );
}

export function TopComments({ brand, productId, sentiment }: { brand: string; productId?: number; sentiment: Sentiment }) {
  const { data, error, loading } = useApi<Comment[]>("/api/top-comments", { brand, product_id: productId, sentiment, limit: 5 });
  if (loading) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!data?.length) return <Empty>No {sentiment} comments yet.</Empty>;
  return (
    <ul className="divide-y divide-slate-100">
      {data.map((c) => (
        <li key={c.comment_id} className="py-3">
          <CommentText text={c.comment_text} />
          <Meta c={c} />
        </li>
      ))}
    </ul>
  );
}

export function VideoList({ brand, productId }: { brand: string; productId?: number }) {
  const { data, error, loading } = useApi<Video[]>("/api/videos", { brand, product_id: productId, limit: 12 });
  if (loading) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!data?.length) return <Empty>No videos linked yet.</Empty>;
  return (
    <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {data.map((v) => (
        <li key={v.video_id}>
          <a href={`https://www.youtube.com/watch?v=${v.video_id}`} target="_blank" rel="noreferrer"
             className="flex gap-3 rounded-lg p-1 hover:bg-slate-50">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={`https://i.ytimg.com/vi/${v.video_id}/mqdefault.jpg`} alt="" loading="lazy"
                 className="h-16 w-28 flex-none rounded bg-slate-200 object-cover"
                 onError={(e) => ((e.target as HTMLImageElement).style.visibility = "hidden")} />
            <div className="min-w-0">
              <div className="line-clamp-2 text-sm font-medium">{v.title}</div>
              <div className="mt-0.5 text-xs text-slate-500">
                {v.channel_name} {v.is_official && <span className="ml-1 rounded bg-brand-light px-1 text-brand-dark">official</span>}
              </div>
              <div className="text-xs text-slate-500">
                {formatNum(v.view_count)} views · {formatNum(v.comment_count)} comments
                {v.extracted_price_pkr ? ` · ${formatPKR(v.extracted_price_pkr)}` : ""}
              </div>
            </div>
          </a>
        </li>
      ))}
    </ul>
  );
}

const SENTIMENT_OPTIONS = ["", "positive", "neutral", "negative"];
const LANGUAGE_OPTIONS = ["", "english", "urdu", "roman_urdu", "mixed", "unknown"];

export function CommentTable({ brand, productId }: { brand: string; productId?: number }) {
  const [filters, setFilters] = useState({
    sentiment: "", language: "", aspect: "", date_from: "", date_to: "", sort: "newest",
  });
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);

  // debounce the keyword search
  useEffect(() => {
    const t = setTimeout(() => {
      setSearch(searchInput.trim());
      setPage(1);
    }, 400);
    return () => clearTimeout(t);
  }, [searchInput]);

  const { data, error, loading } = useApi<CommentPage>("/api/comments", {
    brand, product_id: productId, ...filters, search, page, page_size: 20,
  });
  const set = (k: keyof typeof filters) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => {
    setFilters((f) => ({ ...f, [k]: e.target.value }));
    setPage(1);
  };

  return (
    <div>
      <div className="mb-4 grid grid-cols-2 gap-2 md:grid-cols-4 lg:grid-cols-7">
        <input className="input col-span-2 md:col-span-4 lg:col-span-2" placeholder="Search comments (e.g. quality, delivery, mehnga)"
               value={searchInput} onChange={(e) => setSearchInput(e.target.value)} />
        <select className="input" value={filters.sentiment} onChange={set("sentiment")} aria-label="Sentiment">
          {SENTIMENT_OPTIONS.map((o) => <option key={o} value={o}>{o ? o : "All sentiment"}</option>)}
        </select>
        <select className="input" value={filters.language} onChange={set("language")} aria-label="Language">
          {LANGUAGE_OPTIONS.map((o) => <option key={o} value={o}>{o ? LANGUAGE_LABELS[o] : "All languages"}</option>)}
        </select>
        <select className="input" value={filters.aspect} onChange={set("aspect")} aria-label="Aspect">
          <option value="">All aspects</option>
          {Object.entries(ASPECT_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <input className="input" type="date" value={filters.date_from} onChange={set("date_from")} aria-label="From date" />
        <input className="input" type="date" value={filters.date_to} onChange={set("date_to")} aria-label="To date" />
      </div>

      <div className="mb-2 flex items-center justify-between text-sm text-slate-500">
        <span>
          {data ? `${data.total.toLocaleString()}${data.total_capped ? "+" : ""} comments` : " "}
        </span>
        <select className="input w-auto" value={filters.sort} onChange={set("sort")} aria-label="Sort">
          <option value="newest">Newest</option>
          <option value="oldest">Oldest</option>
          <option value="likes">Most liked</option>
        </select>
      </div>

      {error && <ErrorBox error={error} />}
      {loading && !data && <Loading />}
      {data && data.results.length === 0 && <Empty>No comments match these filters.</Empty>}
      {data && data.results.length > 0 && (
        <div className={`overflow-x-auto ${loading ? "opacity-60" : ""}`}>
          <table className="w-full text-left">
            <thead className="border-b border-slate-200 text-xs uppercase text-slate-500">
              <tr>
                <th className="py-2 pr-3">Comment</th>
                <th className="hidden py-2 pr-3 md:table-cell">Sentiment</th>
                <th className="hidden py-2 pr-3 md:table-cell">Score</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.results.map((c) => (
                <tr key={c.comment_id} className="align-top">
                  <td className="py-3 pr-3">
                    <div className="mb-1 md:hidden"><SentimentBadge value={c.sentiment} /></div>
                    <CommentText text={c.comment_text} />
                    <Meta c={c} />
                  </td>
                  <td className="hidden py-3 pr-3 md:table-cell"><SentimentBadge value={c.sentiment} /></td>
                  <td className="hidden py-3 pr-3 text-sm tabular-nums md:table-cell">
                    {c.score !== null ? c.score.toFixed(2) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data && data.pages > 1 && (
        <div className="mt-4 flex items-center justify-center gap-3 text-sm">
          <button className="btn" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>← Prev</button>
          <span>Page {page} of {data.pages.toLocaleString()}</span>
          <button className="btn" disabled={page >= data.pages} onClick={() => setPage((p) => p + 1)}>Next →</button>
        </div>
      )}
    </div>
  );
}
