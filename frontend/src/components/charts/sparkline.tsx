"use client";

import { cn } from "@/lib/utils";

/**
 * Tiny inline trend line for KPI cards. Purely a visualisation of values that
 * already come from the API — it never invents or smooths data.
 */
export function Sparkline({
  values,
  color = "#4F46E5",
  height = 40,
  className,
  area = true,
  id,
}: {
  values: number[];
  color?: string;
  height?: number;
  className?: string;
  area?: boolean;
  id: string;
}) {
  if (values.length < 2) return <div style={{ height }} className={className} aria-hidden />;

  const w = 100;
  const h = 32;
  const max = Math.max(...values);
  const min = Math.min(...values);
  const span = max - min || 1;
  const step = w / (values.length - 1);
  const points = values.map((v, i) => [i * step, h - ((v - min) / span) * (h - 4) - 2] as const);
  const line = points.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(2)},${y.toFixed(2)}`).join(" ");
  const fill = `${line} L${w},${h} L0,${h} Z`;

  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      preserveAspectRatio="none"
      style={{ height }}
      className={cn("w-full overflow-visible", className)}
      aria-hidden
    >
      {area ? (
        <>
          <defs>
            <linearGradient id={`spark-${id}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={color} stopOpacity={0.25} />
              <stop offset="100%" stopColor={color} stopOpacity={0} />
            </linearGradient>
          </defs>
          <path d={fill} fill={`url(#spark-${id})`} />
        </>
      ) : null}
      <path d={line} fill="none" stroke={color} strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
