"use client";

import { motion } from "motion/react";
import { Appear } from "@/components/diagram/Appear";
import { Label, Svg } from "@/components/diagram/Svg";
import { BODY, EASE } from "@/components/motion/timing";
import { formatNumber } from "@/lib/typography";
import { barRight } from "./shapes";

type Props = {
  rows: { label: string; before: number; after: number }[];
  names: { before: string; after: string };
  width: number;
  max: number;
  delay?: number;
};

/** Two thin bars per row: what was announced (grey) and what was observed (colour). */
export function PairedBars({ rows, names, width, max, delay = BODY }: Props) {
  const k = (width - 80) / max;
  return (
    <Svg width={width} height={rows.length * 122 - 18}>
      {rows.map((r, i) => {
        const y = i * 122;
        const bars = [
          { value: r.before, name: names.before, color: "var(--color-context)", top: y + 36, text: `${r.before} j`, start: delay + i * 0.15 },
          { value: r.after, name: names.after, color: "var(--color-teal-bright)", top: y + 63, text: `${formatNumber(r.after, 1)} j`, start: delay + 0.5 + i * 0.15 },
        ];
        return (
          <g key={r.label}>
            <Label x={0} y={y + 24} size={24} bold>
              {r.label}
            </Label>
            {bars.map((b, j) => (
              <g key={b.name}>
                <motion.path
                  fill={b.color}
                  data-tip={`${r.label}, ${b.name} : ${b.text.replace(" j", " jours")}`}
                  initial={{ d: barRight(0, b.top, 5, 24) }}
                  animate={{ d: barRight(0, b.top, b.value * k, 24) }}
                  transition={{ duration: 0.9, ease: EASE, delay: b.start }}
                />
                <Appear delay={b.start + 0.5} y={0}>
                  <Label x={b.value * k + 10} y={b.top + 20} tone={j ? "ink" : "muted"} bold={!!j}>
                    {b.text}
                  </Label>
                </Appear>
              </g>
            ))}
          </g>
        );
      })}
    </Svg>
  );
}
