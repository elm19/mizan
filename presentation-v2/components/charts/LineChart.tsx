"use client";

import { motion } from "motion/react";
import type { ReactNode } from "react";
import { Label, Svg } from "@/components/diagram/Svg";
import { BODY } from "@/components/motion/timing";

export type Series = { name: string; color: string; points: [x: number, y: number][]; tips: string[] };
export type Scales = { x: (v: number) => number; y: (v: number) => number; plot: { left: number; right: number; top: number; bottom: number } };

type Props = {
  series: Series[];
  width: number;
  height: number;
  xDomain: [number, number];
  yDomain: [number, number];
  log?: boolean;
  xTicks: { at: number; label: string }[];
  yTicks: { at: number; label: string }[];
  xLabel?: string;
  /** Points from this x on are drawn larger. */
  emphasizeFrom?: number;
  delay?: number;
  duration?: number;
  /** Drawn behind / in front of the lines, with access to the scales. */
  behind?: (s: Scales) => ReactNode;
  children?: (s: Scales) => ReactNode;
};

/** Lines that draw themselves from left to right, linear or logarithmic. */
export function LineChart({ series, width, height, xDomain, yDomain, log, xTicks, yTicks, xLabel, emphasizeFrom = Infinity, delay = BODY, duration = 1.6, behind, children }: Props) {
  const plot = { left: 70, right: width - 20, top: 22, bottom: height - (xLabel ? 66 : 40) };
  const t = log ? Math.log10 : (v: number) => v;
  const [y0, y1] = yDomain.map(t);
  const x = (v: number) => plot.left + ((v - xDomain[0]) / (xDomain[1] - xDomain[0])) * (plot.right - plot.left);
  const y = (v: number) => plot.bottom - ((t(v) - y0) / (y1 - y0)) * (plot.bottom - plot.top);
  const scales = { x, y, plot };

  return (
    <Svg width={width} height={height}>
      {yTicks.map((k, i) => (
        <g key={k.at}>
          <path d={`M${plot.left} ${y(k.at)}H${width}`} stroke={i ? "#e1e8e9" : "var(--color-context)"} />
          <Label x={plot.left - 12} y={y(k.at) + 7} size={21} anchor="end" tone="muted">
            {k.label}
          </Label>
        </g>
      ))}
      {xTicks.map((k) => (
        <Label key={k.at} x={x(k.at)} y={plot.bottom + 32} size={21} anchor="middle" tone="muted">
          {k.label}
        </Label>
      ))}
      {xLabel && (
        <Label x={(plot.left + width) / 2} y={height - 4} size={21} anchor="middle" tone="muted">
          {xLabel}
        </Label>
      )}
      {behind?.(scales)}
      {series.map((s) => (
        <g key={s.name}>
          <motion.path
            d={`M${s.points.map(([a, b]) => `${x(a)} ${y(b)}`).join("L")}`}
            fill="none"
            stroke={s.color}
            strokeWidth={4}
            strokeLinejoin="round"
            initial={{ pathLength: 0 }}
            animate={{ pathLength: 1 }}
            transition={{ duration, ease: "easeInOut", delay }}
          />
          {s.points.map(([a, b], i) => (
            <g key={i} data-tip={s.tips[i]}>
              <motion.circle
                cx={x(a)}
                cy={y(b)}
                fill={s.color}
                stroke="#fff"
                strokeWidth={2}
                initial={{ r: 0 }}
                animate={{ r: a >= emphasizeFrom ? 8 : 5 }}
                transition={{ duration: 0.3, delay: delay + 0.15 + (duration * i) / s.points.length }}
              />
              <circle cx={x(a)} cy={y(b)} r={15} fill="transparent" />
            </g>
          ))}
        </g>
      ))}
      {children?.(scales)}
    </Svg>
  );
}
