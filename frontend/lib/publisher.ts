"use client";

import { API_URL } from "@/lib/api";

export type UploadStatus = "receiving" | "queued" | "uploading" | "done" | "failed" | "cancelled";
export type Privacy = "private" | "unlisted" | "public";

export interface Upload {
  id: number;
  source: "local" | "r2";
  file_name: string | null;
  /** Local uploads: bytes the server has received from the browser so far. */
  received_bytes: number;
  r2_key: string | null;
  r2_etag: string | null;
  size_bytes: number;
  title: string;
  description: string;
  tags: string[];
  category_id: string;
  privacy_status: Privacy;
  publish_at: string | null;
  status: UploadStatus;
  bytes_sent: number;
  attempts: number;
  cancel_requested: boolean;
  youtube_video_id: string | null;
  youtube_url: string | null;
  studio_url: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface R2Video {
  key: string;
  name: string;
  size: number;
  etag: string;
  last_modified: string | null;
  too_large: boolean;
  upload: Upload | null;
  changed_since_upload: boolean;
}

export interface VideoList {
  bucket: string;
  prefix: string | null;
  truncated: boolean;
  videos: R2Video[];
}

export interface PublisherStatus {
  r2: { configured: boolean; bucket: string | null; prefix: string | null };
  google: { configured: boolean; redirect_uri: string };
  youtube: {
    connected: boolean;
    needs_reauth: boolean;
    channel_id: string | null;
    channel_title: string | null;
    channel_thumbnail: string | null;
    channel_url: string | null;
    connected_at: string | null;
  };
  defaults: { privacy_status: Privacy };
  categories: { id: string; name: string }[];
  runner_enabled: boolean;
}

/** The video details entered in the upload form. */
export interface VideoDetails {
  title: string;
  description: string;
  tags: string[];
  category_id: string;
  privacy_status: Privacy;
  publish_at: string | null;
  made_for_kids: boolean;
  contains_synthetic_media: boolean;
  notify_subscribers: boolean;
  allow_duplicate: boolean;
}

/** An API error. `code` (and `received`) are set for errors the page handles specially. */
export class ApiError extends Error {
  status: number;
  code?: string;
  received?: number;
  constructor(message: string, status: number, code?: string, received?: number) {
    super(message);
    this.status = status;
    this.code = code;
    this.received = received;
  }
}

async function toApiError(res: Response): Promise<ApiError> {
  let message = `${res.status} ${res.statusText}`;
  let code: string | undefined;
  let received: number | undefined;
  try {
    const detail = (await res.json())?.detail;
    if (typeof detail === "string") message = detail;
    else if (Array.isArray(detail)) message = detail.map((d) => d.msg).join("; ");
    else if (detail?.message) {
      message = detail.message;
      code = detail.code;
      received = typeof detail.received === "number" ? detail.received : undefined;
    }
  } catch {
    /* not JSON */
  }
  return new ApiError(message, res.status, code, received);
}

/** Size of the pieces a video is cut into on its way from the browser to the server. */
export const SEND_CHUNK_BYTES = 8 * 1024 * 1024;

/** Send one piece of a video file. Resolves with the upload's new state. */
export async function sendChunk(id: number, offset: number, piece: Blob, token: string): Promise<Upload> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}/api/publisher/uploads/${id}/data?offset=${offset}`, {
      method: "PUT",
      headers: { "Content-Type": "application/octet-stream", Authorization: `Bearer ${token}` },
      body: piece,
    });
  } catch {
    throw new ApiError("Connection lost.", 0);
  }
  if (!res.ok) throw await toApiError(res);
  return res.json() as Promise<Upload>;
}

const VIDEO_FILE = /\.(mp4|mov|m4v|webm|mkv|avi|mpg|mpeg|wmv|flv|3gp)$/i;
export const VIDEO_ACCEPT = "video/*,.mp4,.mov,.m4v,.webm,.mkv,.avi,.mpg,.mpeg,.wmv,.flv,.3gp";
export const isVideoFile = (f: File) => VIDEO_FILE.test(f.name);

const TOKEN_KEY = "publisher_session";

export function loadToken(): string | null {
  try {
    const raw = sessionStorage.getItem(TOKEN_KEY);
    if (!raw) return null;
    const { token, expires_at } = JSON.parse(raw);
    return new Date(expires_at).getTime() > Date.now() ? token : null;
  } catch {
    return null;
  }
}

export function saveToken(token: string, expires_at: string) {
  try {
    sessionStorage.setItem(TOKEN_KEY, JSON.stringify({ token, expires_at }));
  } catch {
    /* private mode: the session lasts until the tab reloads */
  }
}

export function clearToken() {
  try {
    sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    /* nothing stored */
  }
}

export async function publisherFetch<T>(
  path: string,
  opts: { method?: string; body?: unknown; token?: string | null } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.token) headers["Authorization"] = `Bearer ${opts.token}`;
  let res: Response;
  try {
    res = await fetch(`${API_URL}/api/publisher${path}`, {
      method: opts.method || "GET",
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      cache: "no-store",
    });
  } catch {
    throw new ApiError("Cannot reach the server. Check that the backend is running.", 0);
  }
  if (!res.ok) throw await toApiError(res);
  return res.json() as Promise<T>;
}

export function formatBytes(n: number): string {
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(2) + " GB";
  if (n >= 1024 ** 2) return (n / 1024 ** 2).toFixed(1) + " MB";
  if (n >= 1024) return Math.round(n / 1024) + " KB";
  return n + " B";
}

export function formatDateTime(v: string | null | undefined): string {
  if (!v) return "—";
  return new Date(v).toLocaleString("en-GB", {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

/** "ads/2026/winter_sale-final.mp4" -> "Winter sale final" */
export function titleFromKey(key: string): string {
  const base = (key.split("/").pop() || key).replace(/\.[^.]+$/, "");
  const words = base.replace(/[_\-.]+/g, " ").replace(/\s+/g, " ").trim();
  return (words.charAt(0).toUpperCase() + words.slice(1)).slice(0, 100);
}
