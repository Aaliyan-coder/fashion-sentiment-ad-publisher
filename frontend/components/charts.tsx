"use client";

import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
  ZAxis,
} from "recharts";
import { Aspect, CompareEntry, PriceBand, PriceVideo, Summary, TrendPoint } from "@/lib/api";
import { ASPECT_LABELS, SENTIMENT_COLORS, SERIES_COLORS, formatMonth, formatPKR } from "@/lib/format";
import { Empty } from "./ui";

export function SentimentPie({ summary }: { summary: Summary }) {
  const data = (["positive", "neutral", "negative"] as const)
    .map((s) => ({ name: s, value: summary[s], pct: summary.percent[s] }))
    .filter((d) => d.value > 0);
  if (!data.length) return <Empty>No scored comments yet.</Empty>;
  return (
    <ResponsiveContainer width="100%" height={250}>
      <PieChart margin={{ top: 16, right: 16, bottom: 0, left: 16 }}>
        <Pie data={data} dataKey="value" nameKey="name" innerRadius={50} outerRadius={80} paddingAngle={2}
             label={({ pct }) => `${pct}%`} labelLine={false} isAnimationActive={false}>
          {data.map((d) => (
            <Cell key={d.name} fill={SENTIMENT_COLORS[d.name]} />
          ))}
        </Pie>
        <Tooltip formatter={(v: number, n: string) => [v.toLocaleString(), n]} />
        <Legend verticalAlign="bottom" height={24} />
      </PieChart>
    </ResponsiveContainer>
  );
}

export function TrendChart({ trend }: { trend: TrendPoint[] }) {
  if (trend.length === 0) return <Empty>No dated comments yet.</Empty>;
  const data = trend.map((t) => ({
    month: formatMonth(t.month),
    comments: t.total,
    "% positive": t.percent.positive,
    "% negative": t.percent.negative,
  }));
  return (
    <ResponsiveContainer width="100%" height={260}>
      <ComposedChart data={data} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
        <XAxis dataKey="month" tick={{ fontSize: 11 }} minTickGap={16} />
        <YAxis yAxisId="pct" domain={[0, 100]} tick={{ fontSize: 11 }} unit="%" />
        <YAxis yAxisId="n" orientation="right" tick={{ fontSize: 11 }} width={40} />
        <Tooltip />
        <Legend wrapperStyle={{ fontSize: 12 }} />
        <Bar yAxisId="n" dataKey="comments" fill="#cbd5e1" radius={[3, 3, 0, 0]} isAnimationActive={false} />
        <Line yAxisId="pct" dataKey="% positive" stroke={SENTIMENT_COLORS.positive} strokeWidth={2} dot={false} isAnimationActive={false} />
        <Line yAxisId="pct" dataKey="% negative" stroke={SENTIMENT_COLORS.negative} strokeWidth={2} dot={false} isAnimationActive={false} />
      </ComposedChart>
    </ResponsiveContainer>
  );
}

export function AspectChart({ aspects }: { aspects: Aspect[] }) {
  if (aspects.length === 0) return <Empty>No aspect mentions yet.</Empty>;
  const data = aspects.map((a) => ({
    aspect: ASPECT_LABELS[a.aspect] || a.aspect,
    positive: a.positive,
    neutral: a.neutral,
    negative: a.negative,
  }));
  return (
    <ResponsiveContainer width="100%" height={Math.max(180, data.length * 44)}>
      <BarChart data={data} layout="vertical" margin={{ top: 0, right: 12, left: 8, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" horizontal={false} />
        <XAxis type="number" tick={{ fontSize: 11 }} />
        <YAxis type="category" dataKey="aspect" width={90} tick={{ fontSize: 12 }} />
        <Tooltip />
        <Legend wrapperStyle={{ fontSize: 12 }} />
        {(["positive", "neutral", "negative"] as const).map((s) => (
          <Bar key={s} dataKey={s} stackId="a" fill={SENTIMENT_COLORS[s]} isAnimationActive={false} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

export function CompareSentimentChart({ entries }: { entries: CompareEntry[] }) {
  const data = entries.map((e) => ({ brand: e.brand.name, ...e.summary.percent }));
  return (
    <ResponsiveContainer width="100%" height={260}>
      <BarChart data={data} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" vertical={false} />
        <XAxis dataKey="brand" tick={{ fontSize: 12 }} />
        <YAxis unit="%" domain={[0, 100]} tick={{ fontSize: 11 }} />
        <Tooltip formatter={(v: number) => `${v}%`} />
        <Legend wrapperStyle={{ fontSize: 12 }} />
        {(["positive", "neutral", "negative"] as const).map((s) => (
          <Bar key={s} dataKey={s} fill={SENTIMENT_COLORS[s]} radius={[3, 3, 0, 0]} isAnimationActive={false} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

export function CompareTrendChart({ entries }: { entries: CompareEntry[] }) {
  const months = Array.from(new Set(entries.flatMap((e) => e.trend.map((t) => t.month)))).sort();
  if (!months.length) return <Empty>No trend data yet.</Empty>;
  const data = months.map((m) => {
    const row: Record<string, string | number | null> = { month: formatMonth(m) };
    for (const e of entries) {
      const t = e.trend.find((x) => x.month === m);
      row[e.brand.name] = t ? t.percent.positive : null;
    }
    return row;
  });
  return (
    <ResponsiveContainer width="100%" height={260}>
      <LineChart data={data} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
        <XAxis dataKey="month" tick={{ fontSize: 11 }} minTickGap={16} />
        <YAxis unit="%" domain={[0, 100]} tick={{ fontSize: 11 }} />
        <Tooltip formatter={(v: number) => `${v}% positive`} />
        <Legend wrapperStyle={{ fontSize: 12 }} />
        {entries.map((e, i) => (
          <Line key={e.brand.slug} dataKey={e.brand.name} stroke={SERIES_COLORS[i % SERIES_COLORS.length]}
                strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}

export function PriceBandChart({ bands }: { bands: PriceBand[] }) {
  const data = bands.filter((b) => b.total > 0).map((b) => ({ band: b.label, ...b.percent, total: b.total }));
  if (!data.length) return <Empty>No priced comments yet.</Empty>;
  return (
    <ResponsiveContainer width="100%" height={260}>
      <BarChart data={data} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" vertical={false} />
        <XAxis dataKey="band" tick={{ fontSize: 12 }} />
        <YAxis unit="%" domain={[0, 100]} tick={{ fontSize: 11 }} />
        <Tooltip formatter={(v: number) => `${v}%`} />
        <Legend wrapperStyle={{ fontSize: 12 }} />
        {(["positive", "neutral", "negative"] as const).map((s) => (
          <Bar key={s} dataKey={s} stackId="s" fill={SENTIMENT_COLORS[s]} isAnimationActive={false} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

/** One dot per video: price (log scale) vs % positive comments; dot size = comment count. */
export function PriceScatter({ videos }: { videos: PriceVideo[] }) {
  if (!videos.length) return <Empty>No priced videos with comments yet.</Empty>;
  return (
    <ResponsiveContainer width="100%" height={300}>
      <ScatterChart margin={{ top: 8, right: 16, left: -8, bottom: 8 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
        <XAxis dataKey="price" type="number" scale="log" domain={["auto", "auto"]} name="Price"
               tickFormatter={(v: number) => formatPKR(v)} tick={{ fontSize: 11 }} />
        <YAxis dataKey="pct_positive" type="number" unit="%" domain={[0, 100]} name="Positive" tick={{ fontSize: 11 }} />
        <ZAxis dataKey="comments" range={[30, 400]} name="Comments" />
        <Tooltip cursor={{ strokeDasharray: "3 3" }} content={({ payload }) => {
          const v = payload?.[0]?.payload as PriceVideo | undefined;
          if (!v) return null;
          return (
            <div className="max-w-xs rounded-lg border border-slate-200 bg-white p-2 text-xs shadow">
              <div className="font-semibold">{v.brand} · {formatPKR(v.price)}</div>
              <div className="line-clamp-2 text-slate-600">{v.title}</div>
              <div className="mt-1">{v.pct_positive}% positive of {v.comments} comments</div>
            </div>
          );
        }} />
        <Scatter data={videos} fill={SERIES_COLORS[0]} fillOpacity={0.6} isAnimationActive={false} />
      </ScatterChart>
    </ResponsiveContainer>
  );
}
