"use client";

import { useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { API_URL } from "@/lib/api";

type Message = { role: "user" | "assistant"; content: string };

export default function Chatbot() {
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<Message[]>([{ role: "assistant", content: "Assalam-o-alaikum! I’m your Fashion AI Assistant. Ask me about Pakistani clothing brands, customer sentiment, product quality, or review trends." }]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: "smooth" }); }, [messages, loading, open]);
  useEffect(() => { if (open) inputRef.current?.focus(); }, [open]);

  async function send(event?: FormEvent) {
    event?.preventDefault();
    const message = input.trim();
    if (!message || loading) return;
    const history = messages.slice(-10);
    setMessages((current) => [...current, { role: "user", content: message }]);
    setInput(""); setError(""); setLoading(true);
    try {
      const response = await fetch(`${API_URL}/api/chat`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message, history }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.detail || "Unable to get a response.");
      setMessages((current) => [...current, { role: "assistant", content: data.reply }]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong. Please try again.");
    } finally { setLoading(false); }
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void send(); }
  }

  return (
    <div className="fixed bottom-5 right-5 z-50 flex flex-col items-end gap-3">
      {open && (
        <section aria-label="Fashion AI Assistant chat" className="flex h-[70vh] max-h-[620px] w-[calc(100vw-2rem)] max-w-[390px] flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl">
          <header className="flex items-center justify-between bg-slate-900 px-4 py-3 text-white">
            <div><div className="font-semibold">Fashion AI Assistant</div><div className="text-xs text-slate-300">Powered by Gemini · Project insights</div></div>
            <button type="button" onClick={() => setOpen(false)} aria-label="Close chatbot" className="rounded-lg px-2 py-1 text-xl leading-none hover:bg-white/10">×</button>
          </header>
          <div className="flex-1 space-y-3 overflow-y-auto bg-slate-50 p-3" aria-live="polite">
            {messages.map((message, index) => (
              <div key={`${index}-${message.role}`} className={`flex ${message.role === "user" ? "justify-end" : "justify-start"}`}>
                <div dir="auto" className={`max-w-[88%] whitespace-pre-wrap break-words rounded-2xl px-3 py-2 text-sm leading-relaxed ${message.role === "user" ? "rounded-br-md bg-slate-900 text-white" : "rounded-bl-md border border-slate-200 bg-white text-slate-800"}`}>{message.content}</div>
              </div>
            ))}
            {loading && <div className="w-fit rounded-2xl bg-white px-3 py-2 text-sm text-slate-500 shadow-sm">Thinking…</div>}
            <div ref={bottomRef} />
          </div>
          {error && <p role="alert" className="px-3 pt-2 text-xs text-red-600">{error}</p>}
          <form onSubmit={send} className="flex gap-2 border-t border-slate-200 bg-white p-3">
            <input ref={inputRef} value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={onKeyDown} maxLength={2000} placeholder="Ask about customer reviews…" aria-label="Message" className="min-w-0 flex-1 rounded-xl border border-slate-300 px-3 py-2 text-sm outline-none focus:border-slate-500 focus:ring-2 focus:ring-slate-200" />
            <button type="submit" disabled={!input.trim() || loading} className="rounded-xl bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40">Send</button>
          </form>
          <div className="px-3 pb-2 text-center text-[10px] text-slate-400">Answers are grounded in available project data; AI responses can make mistakes.</div>
        </section>
      )}
      <button type="button" onClick={() => setOpen((value) => !value)} aria-label={open ? "Close Fashion AI Assistant" : "Open Fashion AI Assistant"} aria-expanded={open} className="flex h-14 w-14 items-center justify-center rounded-full bg-slate-900 text-2xl text-white shadow-xl transition hover:scale-105 hover:bg-slate-700 focus:outline-none focus:ring-4 focus:ring-slate-300">{open ? "×" : "✦"}</button>
    </div>
  );
}
