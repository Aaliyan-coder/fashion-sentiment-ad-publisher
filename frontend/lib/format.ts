export const SENTIMENT_COLORS = {
  positive: "#16a34a",
  neutral: "#94a3b8",
  negative: "#dc2626",
} as const;

export const SERIES_COLORS = ["#2563eb", "#d97706", "#7c3aed", "#0d9488"];

export const LANGUAGE_LABELS: Record<string, string> = {
  english: "English",
  urdu: "Urdu",
  roman_urdu: "Roman Urdu",
  mixed: "Mixed",
  unknown: "Emoji / other",
};

export const ASPECT_LABELS: Record<string, string> = {
  quality: "Quality",
  price: "Price / value",
  delivery: "Delivery",
  design: "Design",
  size_fit: "Size / fit",
};

export function formatPKR(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  return "Rs " + Math.round(v).toLocaleString("en-PK");
}

export function formatNum(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  if (v >= 1_000_000) return (v / 1_000_000).toFixed(1).replace(/\.0$/, "") + "M";
  if (v >= 10_000) return (v / 1_000).toFixed(1).replace(/\.0$/, "") + "k";
  return v.toLocaleString("en-PK");
}

export function formatDate(v: string | null | undefined): string {
  if (!v) return "—";
  return new Date(v).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

export function formatMonth(v: string): string {
  return new Date(v + (v.length === 10 ? "T00:00:00" : "")).toLocaleDateString("en-GB", {
    month: "short",
    year: "2-digit",
  });
}

export function titleCase(s: string): string {
  return s.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}
