"use client";

import { motion } from "motion/react";
import { Appear } from "@/components/diagram/Appear";
import { Label, Svg } from "@/components/diagram/Svg";
import { BODY, EASE } from "@/components/motion/timing";
import { rate } from "@/lib/stats";
import { formatNumber } from "@/lib/typography";
import { rateTip, type RateRow } from "./rates";
import { barRight } from "./shapes";
import { Whisker } from "./Whisker";

type Props = { rows: RateRow[]; width: number; labelWidth: number; max: number; ticks: number[]; rowHeight: number; barHeight: number; delay?: number };

/** Success rates as horizontal bars, each with its 95 % interval. */
export function RateBars({ rows, width, labelWidth: x0, max, ticks, rowHeight, barHeight: h, delay = BODY }: Props) {
  const bottom = rows.length * rowHeight;
  const x = (v: number) => x0 + (v / max) * (width - x0 - 30);
  return (
    <Svg width={width} height={bottom + 34}>
      {ticks.map((t) => (
        <g key={t}>
          <path d={`M${x(t)} 0V${bottom}`} stroke={t ? "#e1e8e9" : "var(--color-context)"} />
          <Label x={x(t)} y={bottom + 28} size={21} anchor="middle" tone="muted">{`${t} %`}</Label>
        </g>
      ))}
      {rows.map((r, i) => {
        const { value, low, high } = rate(r.right, r.total);
        const y = i * rowHeight + (rowHeight - h) / 2;
        const start = delay + i * 0.15;
        return (
          <g key={r.label.join()} data-tip={rateTip(r)}>
            <Appear delay={start} y={0}>
              <Label x={x0 - 18} y={y + h / 2 - 3} size={24} anchor="end" bold>{r.label[0]}</Label>
              <Label x={x0 - 18} y={y + h / 2 + 22} size={21} anchor="end" tone="muted">{r.label[1]}</Label>
            </Appear>
            <motion.path
              fill={r.color}
              initial={{ d: barRight(x0, y, 5, h) }}
              animate={{ d: barRight(x0, y, x(value) - x0, h) }}
              transition={{ duration: 0.9, ease: EASE, delay: start }}
            />
            <Whisker from={x(low)} to={x(high)} at={y + h / 2} delay={start + 0.6} />
            <Appear delay={start + 0.6} y={0}>
              <Label x={x0 + 16} y={y + h / 2 + 8} size={22} tone={r.darkText ? "ink" : "white"} bold>{`${r.right} sur ${r.total}`}</Label>
              <Label x={x(high) + 18} y={y + h / 2 + 10} size={29} bold>{`${formatNumber(value)} %`}</Label>
            </Appear>
          </g>
        );
      })}
    </Svg>
  );
}
