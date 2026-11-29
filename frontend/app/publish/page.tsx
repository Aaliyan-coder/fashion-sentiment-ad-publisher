"use client";

import { ChangeEvent, DragEvent, FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Empty, Loading } from "@/components/ui";
import { Modal, Notice, Progress, StatusBadge, UploadDialog } from "@/components/publisher";
import {
  ApiError, PublisherStatus, R2Video, SEND_CHUNK_BYTES, Upload, VIDEO_ACCEPT, VideoDetails, VideoList, clearToken,
  formatBytes, formatDateTime, isVideoFile, loadToken, publisherFetch, saveToken, sendChunk,
} from "@/lib/publisher";

type Flash = { kind: "ok" | "error" | "warn"; text: string } | null;
const isActive = (u: Upload) => u.status === "receiving" || u.status === "queued" || u.status === "uploading";
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/* ------------------------------------------------------------------ */
function SetupNeeded() {
  return (
    <div className="card max-w-2xl space-y-2 text-sm">
      <h2 className="text-base font-semibold">The ad publisher is not set up yet</h2>
      <p>Add these to the project <code>.env</code> file, then restart the backend:</p>
      <pre className="overflow-x-auto rounded-lg bg-slate-900 p-3 text-xs text-slate-100">{`PUBLISHER_ADMIN_PASSWORD=choose-a-long-password
PUBLISHER_SECRET_KEY=a-long-random-string`}</pre>
      <p className="text-slate-500">The README section “Ad publisher” has every step, including Google sign-in.</p>
    </div>
  );
}

function Login({ onLogin }: { onLogin: (token: string) => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await publisherFetch<{ token: string; expires_at: string }>("/login", { method: "POST", body: { password } });
      saveToken(r.token, r.expires_at);
      onLogin(r.token);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed.");
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="card mx-auto mt-10 max-w-sm space-y-3">
      <h2 className="text-lg font-semibold">Sign in to publish ads</h2>
      <label className="block text-sm">
        <span className="mb-1 block font-medium">Admin password</span>
        <input type="password" className="input" value={password} autoFocus autoComplete="current-password"
               onChange={(e) => setPassword(e.target.value)} />
      </label>
      {error && <Notice kind="error">{error}</Notice>}
      <button className="btn-primary w-full" disabled={busy || !password}>{busy ? "Signing in…" : "Sign in"}</button>
    </form>
  );
}

/* ------------------------------------------------------------------ */
function Channel({ status, onConnect, onDisconnect, busy }: {
  status: PublisherStatus; onConnect: () => void; onDisconnect: () => void; busy: boolean;
}) {
  const yt = status.youtube;
  return (
    <section className="card">
      <h2 className="section-title">YouTube channel</h2>
      {!status.google.configured ? (
        <p className="text-sm text-amber-800">
          Google sign-in is not configured. Set <code>GOOGLE_OAUTH_CLIENT_ID</code> and <code>GOOGLE_OAUTH_CLIENT_SECRET</code> in{" "}
          <code>.env</code>, then restart the backend.
        </p>
      ) : yt.connected ? (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            {yt.channel_thumbnail && (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={yt.channel_thumbnail} alt="" className="h-10 w-10 rounded-full" referrerPolicy="no-referrer" />
            )}
            <div className="min-w-0 text-sm">
              <a href={yt.channel_url || "#"} target="_blank" rel="noreferrer" className="block truncate font-semibold hover:underline">
                {yt.channel_title || yt.channel_id}
              </a>
              <div className={yt.needs_reauth ? "text-red-600" : "text-slate-500"}>
                {yt.needs_reauth ? "Sign-in expired. Reconnect to keep uploading." : `Connected ${formatDateTime(yt.connected_at)}`}
              </div>
            </div>
          </div>
          <div className="flex gap-2">
            <button className={yt.needs_reauth ? "btn-primary" : "btn"} onClick={onConnect} disabled={busy}>
              {yt.needs_reauth ? "Reconnect" : "Change channel"}
            </button>
            <button className="btn" onClick={onDisconnect} disabled={busy}>Disconnect</button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-slate-600">Connect the channel your ads should be published to.</p>
          <button className="btn-primary" onClick={onConnect} disabled={busy}>Connect YouTube channel</button>
        </div>
      )}
    </section>
  );
}

function FilePicker({ disabled, onPick }: { disabled: boolean; onPick: (file: File) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const change = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";                       // choosing the same file again must fire `change`
    if (file) onPick(file);
  };
  const drop = (e: DragEvent) => {
    e.preventDefault();
    setOver(false);
    const file = e.dataTransfer.files?.[0];
    if (file && !disabled) onPick(file);
  };
  return (
    <section className="card">
      <h2 className="section-title">Upload a video</h2>
      <div onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}
           className={`flex flex-col items-center gap-2 rounded-xl border-2 border-dashed px-4 py-8 text-center transition-colors ${
             over && !disabled ? "border-brand bg-brand-light/40" : "border-slate-300"}`}>
        <p className="text-sm text-slate-600">Drag a video file here, or</p>
        <button className="btn-primary" disabled={disabled} onClick={() => input.current?.click()}>Choose video from computer</button>
        <p className="text-xs text-slate-500">
          {disabled ? "Connect a YouTube channel first." : "MP4, MOV, M4V, WebM, MKV or AVI. You add the title and details next."}
        </p>
        <input ref={input} type="file" accept={VIDEO_ACCEPT} className="hidden" onChange={change} />
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ */
function Dashboard({ token, onSignOut }: { token: string; onSignOut: () => void }) {
  const [status, setStatus] = useState<PublisherStatus | null>(null);
  const [videos, setVideos] = useState<VideoList | null>(null);
  const [videosError, setVideosError] = useState<string | null>(null);
  const [videosLoading, setVideosLoading] = useState(false);
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [flash, setFlash] = useState<Flash>(null);
  const [busy, setBusy] = useState(false);
  const [pickedFile, setPickedFile] = useState<File | null>(null);
  const [pickedR2, setPickedR2] = useState<R2Video | null>(null);
  const [preview, setPreview] = useState<{ name: string; url: string } | null>(null);
  const [search, setSearch] = useState("");
  const [sending, setSending] = useState<Set<number>>(new Set());   // uploads this tab is sending to the server
  const resumeInput = useRef<HTMLInputElement>(null);
  const resumeTarget = useRef<Upload | null>(null);

  const call = useCallback(async <T,>(path: string, opts: { method?: string; body?: unknown } = {}): Promise<T> => {
    try {
      return await publisherFetch<T>(path, { ...opts, token });
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onSignOut();
      throw err;
    }
  }, [token, onSignOut]);

  const fail = (err: unknown) => setFlash({ kind: "error", text: err instanceof Error ? err.message : "Something went wrong." });
  const patch = (u: Upload) => setUploads((list) => list.map((x) => (x.id === u.id ? u : x)));

  const loadVideos = useCallback(async () => {
    setVideosLoading(true);
    setVideosError(null);
    try {
      setVideos(await call<VideoList>("/videos"));
    } catch (err) {
      setVideosError(err instanceof Error ? err.message : "Could not load videos.");
    } finally {
      setVideosLoading(false);
    }
  }, [call]);

  const loadUploads = useCallback(async () => {
    try {
      setUploads(await call<Upload[]>("/uploads"));
    } catch {
      /* keep showing the last known list; the next poll retries */
    }
  }, [call]);

  // Initial load, and the result of returning from Google sign-in.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("connected")) setFlash({ kind: "ok", text: "YouTube channel connected." });
    if (params.get("oauth_error")) setFlash({ kind: "error", text: params.get("oauth_error") as string });
    if (params.size) window.history.replaceState(null, "", window.location.pathname);

    call<PublisherStatus>("/status").then((s) => {
      setStatus(s);
      if (s.r2.configured) loadVideos();
    }).catch(fail);
    loadUploads();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Poll quickly while something is in progress, slowly otherwise.
  const anyActive = uploads.some(isActive);
  const wasActive = useRef(false);
  useEffect(() => {
    const id = setInterval(loadUploads, anyActive ? 2500 : 20000);
    if (wasActive.current && !anyActive) call<PublisherStatus>("/status").then(setStatus).catch(() => {});
    wasActive.current = anyActive;
    return () => clearInterval(id);
  }, [anyActive, loadUploads, call]);

  // Closing the tab while a file is still travelling to the server would interrupt it.
  useEffect(() => {
    if (sending.size === 0) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [sending]);

  /** Step 1 of 2: send the file to the server piece by piece. The server then sends it to YouTube. */
  const transfer = useCallback(async (upload: Upload, file: File) => {
    const id = upload.id;
    setSending((s) => new Set(s).add(id));
    let offset = upload.received_bytes;
    let failures = 0;
    try {
      while (offset < file.size) {
        try {
          const updated = await sendChunk(id, offset, file.slice(offset, offset + SEND_CHUNK_BYTES), token);
          offset = updated.received_bytes;
          failures = 0;
          setUploads((list) => list.map((x) => (x.id === id ? updated : x)));
        } catch (err) {
          const api = err instanceof ApiError ? err : null;
          if (api?.code === "offset" && api.received !== undefined) {
            offset = api.received;                 // the server already has more (or less): continue from there
            continue;
          }
          if (api?.status === 401) { onSignOut(); return; }
          if (api && api.status >= 400 && api.status < 500) {
            if (api.status !== 409) fail(err);     // 409 = cancelled meanwhile; nothing to report
            return;
          }
          failures += 1;                           // network trouble or a server hiccup: wait and retry
          if (failures > 8) {
            setFlash({ kind: "warn", text: `Sending “${file.name}” was interrupted. Press Resume in the history when the connection is back.` });
            return;
          }
          await sleep(Math.min(30000, 1000 * 2 ** failures));
        }
      }
    } finally {
      setSending((s) => { const n = new Set(s); n.delete(id); return n; });
      loadUploads();
    }
  }, [token, onSignOut, loadUploads]);

  // Live upload state per R2 file: an active upload wins, then a finished one, then the latest attempt.
  const byKey = useMemo(() => {
    const rank = (u: Upload) => (isActive(u) ? 2 : u.status === "done" ? 1 : 0);
    const map = new Map<string, Upload>();
    for (const u of uploads) {
      if (!u.r2_key) continue;
      const cur = map.get(u.r2_key);
      if (!cur || rank(u) > rank(cur)) map.set(u.r2_key, u);
    }
    return map;
  }, [uploads]);

  const connect = async () => {
    setBusy(true);
    try {
      const { url } = await call<{ url: string }>("/oauth/start");
      window.location.href = url;
    } catch (err) {
      fail(err);
      setBusy(false);
    }
  };

  const disconnect = async () => {
    if (!window.confirm("Disconnect this YouTube channel? Uploads in progress will fail.")) return;
    setBusy(true);
    try {
      await call("/youtube", { method: "DELETE" });
      setStatus(await call<PublisherStatus>("/status"));
      setFlash({ kind: "ok", text: "YouTube channel disconnected." });
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  const pickFile = (file: File) => {
    if (!isVideoFile(file)) return setFlash({ kind: "error", text: `“${file.name}” is not a video file. Choose an MP4, MOV, M4V, WebM, MKV or AVI.` });
    if (file.size === 0) return setFlash({ kind: "error", text: `“${file.name}” is empty.` });
    setFlash(null);
    setPickedFile(file);
  };

  const submitFile = async (details: VideoDetails) => {
    const file = pickedFile as File;
    const created = await call<Upload>("/uploads/local", {
      method: "POST",
      body: { ...details, file_name: file.name, size_bytes: file.size, content_type: file.type },
    });
    setUploads((list) => [created, ...list]);
    setPickedFile(null);
    setFlash({ kind: "ok", text: `Uploading “${created.title}”. Keep this tab open until step 1 finishes.` });
    void transfer(created, file);
  };

  const submitR2 = async (details: VideoDetails) => {
    const created = await call<Upload>("/uploads", { method: "POST", body: { ...details, key: (pickedR2 as R2Video).key } });
    setUploads((list) => [created, ...list]);
    setPickedR2(null);
    setFlash({ kind: "ok", text: `“${created.title}” was added to the upload queue.` });
  };

  const act = async (u: Upload, action: "cancel" | "retry") => {
    try {
      patch(await call<Upload>(`/uploads/${u.id}/${action}`, { method: "POST" }));
    } catch (err) {
      fail(err);
    }
  };

  const askResume = (u: Upload) => {
    resumeTarget.current = u;
    resumeInput.current?.click();
  };

  const resume = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    const target = resumeTarget.current;
    e.target.value = "";
    if (!file || !target) return;
    if (file.name !== target.file_name || file.size !== target.size_bytes) {
      return setFlash({ kind: "error", text: `That is a different file. Choose “${target.file_name}” (${formatBytes(target.size_bytes)}) to continue.` });
    }
    setFlash(null);
    void transfer(target, file);
  };

  const openPreview = async (v: R2Video) => {
    try {
      const { url } = await call<{ url: string }>(`/videos/preview?key=${encodeURIComponent(v.key)}`);
      setPreview({ name: v.name, url });
    } catch (err) {
      fail(err);
    }
  };

  if (!status) return <Loading />;
  const canUpload = status.youtube.connected && !status.youtube.needs_reauth;
  const shown = (videos?.videos || []).filter((v) => v.name.toLowerCase().includes(search.trim().toLowerCase()));

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold">Publish ads</h1>
          <p className="text-sm text-slate-500">Upload ad videos from your computer to your YouTube channel.</p>
        </div>
        <button className="btn" onClick={onSignOut}>Sign out</button>
      </div>

      {flash && <Notice kind={flash.kind} onClose={() => setFlash(null)}>{flash.text}</Notice>}
      {!status.runner_enabled && (
        <Notice kind="warn">The upload runner is switched off (<code>PUBLISHER_RUNNER_ENABLED=false</code>), so queued uploads will not start.</Notice>
      )}

      <Channel status={status} onConnect={connect} onDisconnect={disconnect} busy={busy} />
      <FilePicker disabled={!canUpload} onPick={pickFile} />

      {status.r2.configured && (
        <section className="card">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="section-title !mb-0">Videos in Cloudflare R2{videos ? ` (${videos.videos.length})` : ""}</h2>
            <div className="flex gap-2">
              <input className="input w-44" placeholder="Search files" value={search} aria-label="Search files"
                     onChange={(e) => setSearch(e.target.value)} />
              <button className="btn" onClick={loadVideos} disabled={videosLoading}>{videosLoading ? "Refreshing…" : "Refresh"}</button>
            </div>
          </div>

          {videosError && <Notice kind="error">{videosError}</Notice>}
          {!videos && videosLoading && <Loading label="Reading the bucket…" />}
          {videos && videos.videos.length === 0 && (
            <Empty>No video files found in this {videos.prefix ? "folder" : "bucket"}.</Empty>
          )}
          {videos && videos.videos.length > 0 && shown.length === 0 && <Empty>No file matches “{search}”.</Empty>}
          {videos?.truncated && <p className="mb-2 text-xs text-slate-500">Showing the 1,000 most recent files.</p>}

          {shown.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                    <th className="py-2 pr-3">File</th>
                    <th className="py-2 pr-3">Size</th>
                    <th className="py-2 pr-3">Added to R2</th>
                    <th className="py-2 pr-3">YouTube</th>
                    <th className="py-2 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {shown.map((v) => {
                    const up = byKey.get(v.key) || v.upload;
                    const stale = up?.status === "done" && up.r2_etag !== v.etag;
                    return (
                      <tr key={v.key}>
                        <td className="max-w-[18rem] py-2 pr-3"><div className="break-all font-medium">{v.name}</div></td>
                        <td className="whitespace-nowrap py-2 pr-3 tabular-nums">{formatBytes(v.size)}</td>
                        <td className="whitespace-nowrap py-2 pr-3 text-slate-500">{formatDateTime(v.last_modified)}</td>
                        <td className="py-2 pr-3">
                          {!up ? <span className="text-xs text-slate-400">Not uploaded</span>
                            : up.status === "uploading" ? <Progress upload={up} />
                            : (
                              <div className="flex flex-wrap items-center gap-2">
                                <StatusBadge upload={up} />
                                {up.youtube_url && <a href={up.youtube_url} target="_blank" rel="noreferrer" className="text-xs text-brand-dark hover:underline">Watch</a>}
                                {stale && <span className="text-xs text-amber-700">file changed since</span>}
                              </div>
                            )}
                        </td>
                        <td className="whitespace-nowrap py-2 text-right">
                          <button className="btn mr-2" onClick={() => openPreview(v)}>Preview</button>
                          <button className="btn-primary" onClick={() => setPickedR2(v)}
                                  disabled={!canUpload || v.too_large || (!!up && isActive(up))}
                                  title={v.too_large ? "Larger than YouTube's 256 GB limit" : undefined}>
                            {up?.status === "done" ? "Upload again" : "Upload"}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      <section className="card">
        <h2 className="section-title">Upload history</h2>
        {uploads.length === 0 ? <Empty>Nothing uploaded yet.</Empty> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                  <th className="py-2 pr-3">Video</th>
                  <th className="py-2 pr-3">Visibility</th>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2 pr-3">Started</th>
                  <th className="py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {uploads.map((u) => {
                  const paused = u.status === "receiving" && !sending.has(u.id);   // this tab is not sending it
                  const showBar = (u.status === "receiving" && !paused) || (u.status === "uploading" && !u.cancel_requested);
                  return (
                    <tr key={u.id} className="align-top">
                      <td className="max-w-[20rem] py-2 pr-3">
                        <div className="font-medium">{u.title}</div>
                        <div className="break-all text-xs text-slate-500">{u.file_name || u.r2_key} · {formatBytes(u.size_bytes)}</div>
                        {u.error && <div className="mt-1 text-xs text-red-600">{u.error}</div>}
                        {paused && (
                          <div className="mt-1 text-xs text-amber-700">
                            {formatBytes(u.received_bytes)} of {formatBytes(u.size_bytes)} reached the server. Press Resume and choose the same file to continue.
                          </div>
                        )}
                      </td>
                      <td className="py-2 pr-3 capitalize">
                        {u.publish_at ? <>Scheduled<div className="text-xs normal-case text-slate-500">{formatDateTime(u.publish_at)}</div></> : u.privacy_status}
                      </td>
                      <td className="py-2 pr-3">{showBar ? <Progress upload={u} /> : <StatusBadge upload={u} />}</td>
                      <td className="whitespace-nowrap py-2 pr-3 text-slate-500">{formatDateTime(u.created_at)}</td>
                      <td className="space-x-2 whitespace-nowrap py-2 text-right">
                        {u.youtube_url && <a className="btn inline-block" href={u.youtube_url} target="_blank" rel="noreferrer">Watch</a>}
                        {u.studio_url && <a className="btn inline-block" href={u.studio_url} target="_blank" rel="noreferrer">Edit in Studio</a>}
                        {paused && <button className="btn-primary" onClick={() => askResume(u)}>Resume</button>}
                        {isActive(u) && <button className="btn" disabled={u.cancel_requested} onClick={() => act(u, "cancel")}>Cancel</button>}
                        {(u.status === "failed" || (u.status === "cancelled" && u.source === "r2")) && (
                          <button className="btn" onClick={() => act(u, "retry")}>Retry</button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <input ref={resumeInput} type="file" accept={VIDEO_ACCEPT} className="hidden" onChange={resume} />
      </section>

      {pickedFile && (
        <UploadDialog video={{ name: pickedFile.name, size: pickedFile.size }} status={status}
                      onSubmit={submitFile} onClose={() => setPickedFile(null)} />
      )}
      {pickedR2 && (
        <UploadDialog video={{ name: pickedR2.name, size: pickedR2.size }} status={status}
                      onSubmit={submitR2} onClose={() => setPickedR2(null)} />
      )}
      {preview && (
        <Modal title={preview.name} onClose={() => setPreview(null)} wide>
          <video src={preview.url} controls autoPlay className="max-h-[70vh] w-full rounded-lg bg-black" />
        </Modal>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
export default function PublishPage() {
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(null);

  useEffect(() => {
    setToken(loadToken());
    publisherFetch<{ auth_configured: boolean }>("/config")
      .then((c) => setConfigured(c.auth_configured))
      .catch((e: Error) => setError(e.message));
  }, []);

  const signOut = useCallback(() => {
    clearToken();
    setToken(null);
  }, []);

  if (error) return <Notice kind="error">{error}</Notice>;
  if (configured === null) return <Loading />;
  if (!configured) return <SetupNeeded />;
  if (!token) return <Login onLogin={setToken} />;
  return <Dashboard token={token} onSignOut={signOut} />;
}
