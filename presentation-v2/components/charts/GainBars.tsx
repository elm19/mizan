"use client";

import { motion } from "motion/react";
import { Appear } from "@/components/diagram/Appear";
import { Label, Svg } from "@/components/diagram/Svg";
import { BODY, EASE } from "@/components/motion/timing";
import { formatNumber } from "@/lib/typography";

type Props = {
  /** Values in percent, positive or negative. */
  rows: { label: string; value: number; color: string }[];
  width: number;
  /** Where zero is, and pixels per point. */
  zero: number;
  scale: number;
  labelWidth: number;
  rowHeight: number;
  barHeight: number;
  delay?: number;
};

/** Horizontal bars on both sides of zero. The value is always written on the right. */
export function GainBars({ rows, width, zero, scale, labelWidth, rowHeight, barHeight: h, delay = BODY }: Props) {
  const height = rows.length * rowHeight;
  return (
    <Svg width={width} height={height}>
      {rows.map((r, i) => {
        const y = i * rowHeight + (rowHeight - h) / 2;
        const w = Math.abs(r.value) * scale;
        const start = delay + i * 0.12;
        const text = `${r.value < 0 ? "−" : ""}${formatNumber(Math.abs(r.value))} %`;
        return (
          <g key={r.label} data-tip={`${r.label} : ${r.value < 0 ? "−" : ""}${formatNumber(Math.abs(r.value), 1)} %`}>
            <Appear delay={start} y={0}>
              <Label x={labelWidth} y={y + h / 2 + 8} size={24} anchor="end">{r.label}</Label>
            </Appear>
            <motion.rect
              y={y} height={h} rx={4} fill={r.color}
              initial={{ x: zero, width: 0 }}
              animate={{ x: r.value < 0 ? zero - w : zero, width: w }}
              transition={{ duration: 0.9, ease: EASE, delay: start }}
            />
            <Appear delay={start + 0.5} y={0}>
              <Label x={zero + Math.max(r.value * scale, 0) + 12} y={y + h / 2 + 9} size={26} bold>{text}</Label>
            </Appear>
          </g>
        );
      })}
      <path d={`M${zero} 0V${height}`} stroke="var(--color-context)" strokeWidth={2} />
    </Svg>
  );
}
