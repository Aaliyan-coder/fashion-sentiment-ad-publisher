"use client";

import { FormEvent, ReactNode, useEffect, useState } from "react";
import {
  ApiError, Privacy, PublisherStatus, Upload, VideoDetails, formatBytes, titleFromKey,
} from "@/lib/publisher";

const STATUS_STYLE: Record<Upload["status"], { label: string; cls: string }> = {
  receiving: { label: "Waiting for file", cls: "bg-amber-50 text-amber-800" },
  queued: { label: "Queued", cls: "bg-slate-100 text-slate-700" },
  uploading: { label: "Uploading", cls: "bg-blue-50 text-blue-700" },
  done: { label: "On YouTube", cls: "bg-green-50 text-green-700" },
  failed: { label: "Failed", cls: "bg-red-50 text-red-700" },
  cancelled: { label: "Cancelled", cls: "bg-slate-100 text-slate-500" },
};

export function StatusBadge({ upload }: { upload: Upload }) {
  const s = STATUS_STYLE[upload.status];
  const label = upload.status === "uploading" && upload.cancel_requested ? "Cancelling" : s.label;
  return <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-semibold ${s.cls}`}>{label}</span>;
}

/** Progress of one of the two legs: computer → server ("receiving"), then server → YouTube. */
export function Progress({ upload }: { upload: Upload }) {
  const receiving = upload.status === "receiving";
  const done = receiving ? upload.received_bytes : upload.bytes_sent;
  const pct = upload.size_bytes ? Math.min(100, Math.floor((100 * done) / upload.size_bytes)) : 0;
  const label = receiving ? "Step 1 of 2 · sending to server" : "Step 2 of 2 · sending to YouTube";
  return (
    <div className="min-w-[11rem]">
      <div className="text-xs font-medium text-slate-600">{label}</div>
      <div className="mt-1 h-2 w-full overflow-hidden rounded-full bg-slate-100" role="progressbar"
           aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={`${label}: ${upload.title}`}>
        <div className={`h-full rounded-full transition-all ${receiving ? "bg-amber-500" : "bg-brand"}`} style={{ width: `${pct}%` }} />
      </div>
      <div className="mt-0.5 text-xs tabular-nums text-slate-500">
        {pct}% · {formatBytes(done)} of {formatBytes(upload.size_bytes)}
      </div>
    </div>
  );
}

export function Notice({ kind, children, onClose }: { kind: "ok" | "error" | "warn"; children: ReactNode; onClose?: () => void }) {
  const cls = kind === "ok" ? "border-green-200 bg-green-50 text-green-800"
            : kind === "warn" ? "border-amber-200 bg-amber-50 text-amber-900"
            : "border-red-200 bg-red-50 text-red-700";
  return (
    <div className={`flex items-start justify-between gap-3 rounded-xl border px-4 py-3 text-sm ${cls}`}
         role={kind === "error" ? "alert" : "status"}>
      <div>{children}</div>
      {onClose && <button onClick={onClose} aria-label="Dismiss" className="shrink-0 font-bold opacity-60 hover:opacity-100">×</button>}
    </div>
  );
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prev;
    };
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-slate-900/50 p-0 sm:items-center sm:p-4"
         onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div role="dialog" aria-modal="true" aria-label={title}
           className={`flex max-h-[92vh] w-full flex-col rounded-t-2xl bg-white shadow-xl sm:rounded-2xl ${wide ? "sm:max-w-3xl" : "sm:max-w-xl"}`}>
        <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-5 py-3">
          <h2 className="truncate font-semibold">{title}</h2>
          <button onClick={onClose} aria-label="Close" className="rounded-lg px-2 text-xl text-slate-500 hover:bg-slate-100">×</button>
        </div>
        <div className="overflow-y-auto px-5 py-4">{children}</div>
      </div>
    </div>
  );
}

function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 flex items-baseline justify-between text-sm font-medium">
        {label}
        {hint && <span className="text-xs font-normal text-slate-500">{hint}</span>}
      </span>
      {children}
    </label>
  );
}

const VISIBILITY: { value: Privacy; label: string; hint: string }[] = [
  { value: "private", label: "Private", hint: "Only you and people you choose" },
  { value: "unlisted", label: "Unlisted", hint: "Anyone with the link; use this for ad campaigns" },
  { value: "public", label: "Public", hint: "Everyone, shown on the channel" },
];

/** Local "YYYY-MM-DDTHH:mm" one hour from now, for the datetime-local default. */
function inOneHour(): string {
  const d = new Date(Date.now() + 3600_000);
  d.setSeconds(0, 0);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

export function UploadDialog({ video, status, onSubmit, onClose }: {
  video: { name: string; size: number };
  status: PublisherStatus;
  onSubmit: (details: VideoDetails) => Promise<void>;
  onClose: () => void;
}) {
  const [title, setTitle] = useState(() => titleFromKey(video.name));
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState("");
  const [category, setCategory] = useState(status.categories[0]?.id || "22");
  const [privacy, setPrivacy] = useState<Privacy>(status.defaults.privacy_status);
  const [scheduled, setScheduled] = useState(false);
  const [publishAt, setPublishAt] = useState(inOneHour);
  const [kids, setKids] = useState(false);
  const [synthetic, setSynthetic] = useState(false);
  const [notify, setNotify] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [duplicate, setDuplicate] = useState(false);

  const submit = async (e: FormEvent | null, allowDuplicate = false) => {
    e?.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSubmit({
        title,
        description,
        tags: tags.split(",").map((t) => t.trim()).filter(Boolean),
        category_id: category,
        privacy_status: scheduled ? "private" : privacy,
        publish_at: scheduled ? new Date(publishAt).toISOString() : null,
        made_for_kids: kids,
        contains_synthetic_media: synthetic,
        notify_subscribers: notify,
        allow_duplicate: allowDuplicate,
      });
    } catch (err) {
      if (err instanceof ApiError && err.code === "already_published") setDuplicate(true);
      else setError(err instanceof Error ? err.message : "Something went wrong.");
      setBusy(false);
    }
  };

  return (
    <Modal title="Upload to YouTube" onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <div className="rounded-lg bg-slate-50 px-3 py-2 text-sm">
          <div className="break-all font-medium">{video.name}</div>
          <div className="text-xs text-slate-500">
            {formatBytes(video.size)} · to <span className="font-medium text-slate-700">{status.youtube.channel_title}</span>
          </div>
        </div>

        <Field label="Title" hint={`${title.length}/100`}>
          <input className="input" value={title} maxLength={100} required autoFocus
                 onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <Field label="Description" hint="optional">
          <textarea className="input min-h-[6rem]" value={description} maxLength={5000}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="What the ad is about, links, offer details…" />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Tags" hint="comma-separated">
            <input className="input" value={tags} onChange={(e) => setTags(e.target.value)} placeholder="lawn, winter sale" />
          </Field>
          <Field label="Category">
            <select className="input" value={category} onChange={(e) => setCategory(e.target.value)}>
              {status.categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </Field>
        </div>

        <fieldset>
          <legend className="mb-1 text-sm font-medium">Visibility</legend>
          <div className="space-y-1">
            {VISIBILITY.map((v) => (
              <label key={v.value} className={`flex cursor-pointer items-start gap-2 rounded-lg border px-3 py-2 text-sm ${
                !scheduled && privacy === v.value ? "border-brand bg-brand-light/40" : "border-slate-200"} ${scheduled ? "opacity-50" : ""}`}>
                <input type="radio" name="privacy" className="mt-1" disabled={scheduled}
                       checked={!scheduled && privacy === v.value} onChange={() => setPrivacy(v.value)} />
                <span><span className="font-medium">{v.label}</span> <span className="text-slate-500">· {v.hint}</span></span>
              </label>
            ))}
            <label className={`flex cursor-pointer items-start gap-2 rounded-lg border px-3 py-2 text-sm ${
              scheduled ? "border-brand bg-brand-light/40" : "border-slate-200"}`}>
              <input type="checkbox" className="mt-1" checked={scheduled} onChange={(e) => setScheduled(e.target.checked)} />
              <span className="flex-1">
                <span className="font-medium">Schedule</span>{" "}
                <span className="text-slate-500">· stays private, goes public at the time you pick</span>
                {scheduled && (
                  <input type="datetime-local" className="input mt-2" value={publishAt} required
                         onChange={(e) => setPublishAt(e.target.value)} aria-label="Publish time (your local time)" />
                )}
              </span>
            </label>
          </div>
        </fieldset>

        <fieldset>
          <legend className="mb-1 text-sm font-medium">Audience <span className="font-normal text-slate-500">(required by YouTube)</span></legend>
          <div className="flex flex-wrap gap-4 text-sm">
            <label className="flex items-center gap-2"><input type="radio" name="kids" checked={!kids} onChange={() => setKids(false)} /> Not made for kids</label>
            <label className="flex items-center gap-2"><input type="radio" name="kids" checked={kids} onChange={() => setKids(true)} /> Made for kids</label>
          </div>
        </fieldset>

        <div className="space-y-1 text-sm">
          <label className="flex items-start gap-2">
            <input type="checkbox" className="mt-1" checked={synthetic} onChange={(e) => setSynthetic(e.target.checked)} />
            <span>Contains realistic altered or AI-generated content <span className="text-slate-500">(YouTube disclosure)</span></span>
          </label>
          <label className="flex items-start gap-2">
            <input type="checkbox" className="mt-1" checked={notify} onChange={(e) => setNotify(e.target.checked)} />
            <span>Notify subscribers when it goes public</span>
          </label>
        </div>

        {error && <Notice kind="error">{error}</Notice>}
        {duplicate && (
          <Notice kind="warn">
            This video is already on YouTube. Uploading again creates a second video.
            <div className="mt-2 flex gap-2">
              <button type="button" className="btn" disabled={busy} onClick={() => submit(null, true)}>Upload again anyway</button>
              <button type="button" className="btn" onClick={onClose}>Keep the existing one</button>
            </div>
          </Notice>
        )}

        <div className="flex justify-end gap-2 border-t border-slate-100 pt-3">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn-primary" disabled={busy || !title.trim() || duplicate}>
            {busy ? "Adding…" : "Upload to YouTube"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
