"use client";

import { useEffect, useState } from "react";

export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");

export type Sentiment = "positive" | "neutral" | "negative";
export type Percent = Record<Sentiment, number>;

export interface Summary {
  total_comments: number;
  scored_comments: number;
  positive: number;
  neutral: number;
  negative: number;
  replies: number;
  video_count: number;
  percent: Percent;
  avg_score: number | null;
  languages: Record<"english" | "urdu" | "roman_urdu" | "mixed", number>;
  first_comment_at: string | null;
  last_comment_at: string | null;
}

export interface Brand extends Summary {
  id: number;
  slug: string;
  name: string;
  website: string | null;
  item_count: number;
}

export interface BrandRef {
  id: number;
  slug: string;
  name: string;
  website: string | null;
}

export interface Item extends Summary {
  id: number;
  name: string;
  category: string;
  collection: string | null;
  price_pkr: number | null;
  video_price_pkr: number | null;
  price_source: string | null;
  url: string | null;
  is_general: boolean;
}

export interface TrendPoint {
  month: string;
  total: number;
  positive: number;
  neutral: number;
  negative: number;
  avg_score: number | null;
  percent: Percent;
}

export interface Aspect {
  aspect: string;
  total: number;
  positive: number;
  neutral: number;
  negative: number;
  percent: Percent;
}

export interface SummaryResponse {
  brand: BrandRef;
  item: (Omit<Item, keyof Summary | "price_source"> & { in_stock: boolean | null }) | null;
  summary: Summary;
  trend: TrendPoint[];
  aspects: Aspect[];
}

export interface Comment {
  comment_id: string;
  comment_text: string;
  author: string | null;
  like_count: number;
  published_at: string | null;
  is_reply?: boolean;
  language: string | null;
  video_id: string;
  sentiment?: Sentiment | null;
  label?: Sentiment;
  score: number | null;
  confidence: number | null;
  aspects: string[] | null;
}

export interface CommentPage {
  page: number;
  page_size: number;
  total: number;
  total_capped: boolean;
  pages: number;
  results: Comment[];
}

export interface Video {
  video_id: string;
  title: string;
  channel_name: string | null;
  published_at: string | null;
  view_count: number | null;
  comment_count: number | null;
  is_official: boolean;
  match_confidence: number | null;
  match_method: string | null;
  extracted_price_pkr: number | null;
  item: string | null;
}

export interface CompareEntry {
  brand: BrandRef;
  summary: Summary;
  trend: TrendPoint[];
  aspects: Aspect[];
  top_items: {
    id: number;
    name: string;
    category: string;
    price_pkr: number | null;
    total_comments: number;
    percent: Percent;
  }[];
}

type Params = Record<string, string | number | boolean | undefined | null>;

export function buildUrl(path: string, params?: Params): string {
  const url = new URL(API_URL + path);
  for (const [k, v] of Object.entries(params || {})) {
    if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  }
  return url.toString();
}

export async function apiGet<T>(path: string, params?: Params, signal?: AbortSignal): Promise<T> {
  const res = await fetch(buildUrl(path, params), { signal });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

/** Fetch on mount and whenever path/params change. Pass path=null to skip. */
export function useApi<T>(path: string | null, params?: Params) {
  const key = path ? buildUrl(path, params) : null;
  const [state, setState] = useState<{ data: T | null; error: string | null; loading: boolean }>({
    data: null,
    error: null,
    loading: !!path,
  });

  useEffect(() => {
    if (!path) return;
    const ctrl = new AbortController();
    setState((s) => ({ ...s, loading: true, error: null }));
    apiGet<T>(path, params, ctrl.signal)
      .then((data) => setState({ data, error: null, loading: false }))
      .catch((e: Error) => {
        if (e.name !== "AbortError") setState({ data: null, error: e.message, loading: false });
      });
    return () => ctrl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  return state;
}

export interface PriceBand {
  key: string;
  label: string;
  min_pkr: number;
  max_pkr: number | null;
  total: number;
  videos: number;
  brands: number;
  positive: number;
  neutral: number;
  negative: number;
  share: number;
  percent: Percent;
  avg_score: number | null;
  price_range: [number | null, number | null];
  median_price: number | null;
  aspects: Aspect[];
}

export interface PriceVideo {
  video_id: string;
  title: string;
  brand_slug: string;
  brand: string;
  band: string;
  price: number;
  comments: number;
  avg_score: number;
  pct_positive: number;
}

export interface PriceClusters {
  bands: PriceBand[];
  total_priced_comments: number;
  correlation: { r: number | null; n: number };
  videos: PriceVideo[];
}
