"use client";

import { motion } from "motion/react";
import { Appear } from "@/components/diagram/Appear";
import { Label, Svg } from "@/components/diagram/Svg";
import { BODY, EASE } from "@/components/motion/timing";
import { rate } from "@/lib/stats";
import { formatNumber } from "@/lib/typography";
import { rateTip, type RateRow } from "./rates";
import { barUp } from "./shapes";
import { Whisker } from "./Whisker";

type Props = {
  rows: RateRow[];
  /** Third line under each column. */
  detail: (row: RateRow) => string;
  width: number;
  height: number;
  max: number;
  barWidth: number;
  /** Writes the values at the foot of the columns: keeps them clear of the reference line. */
  valuesInside?: boolean;
  /** Dashed line to compare the columns with. */
  reference?: { at: number; label: string };
  /** Seconds between two columns: leave the time to comment on each. */
  pace?: number;
  delay?: number;
};

const TOP = 44;
const LABELS = 108;

/** Success rates as columns, each with its 95 % interval. */
export function RateColumns({ rows, detail, width, height, max, barWidth: w, valuesInside, reference, pace = 0.15, delay = BODY }: Props) {
  const base = height - LABELS;
  const y = (v: number) => base - (v / max) * (base - TOP);
  const slot = width / rows.length;
  return (
    <Svg width={width} height={height}>
      {reference && (
        <>
          <path d={`M0 ${y(reference.at)}H${width}`} stroke="var(--color-wire)" strokeWidth={2.5} strokeDasharray="9 7" />
          <Label x={0} y={y(reference.at) - 12} size={22} tone="muted">{reference.label}</Label>
        </>
      )}
      <path d={`M0 ${base}H${width}`} stroke="var(--color-context)" />
      {rows.map((r, i) => {
        const { value, low, high } = rate(r.right, r.total);
        const cx = slot * (i + 0.5);
        const start = delay + i * pace;
        return (
          <g key={r.label.join()} data-tip={rateTip(r)}>
            <motion.path
              fill={r.color}
              initial={{ d: barUp(cx - w / 2, base - 5, w, 5) }}
              animate={{ d: barUp(cx - w / 2, y(value), w, base - y(value)) }}
              transition={{ duration: 0.9, ease: EASE, delay: start }}
            />
            <Whisker vertical from={y(low)} to={y(high)} at={cx} delay={start + 0.6} />
            <Appear delay={start + 0.6} y={10}>
              <Label x={cx} y={valuesInside ? base - 22 : y(high) - 18} size={38} anchor="middle" tone={valuesInside ? "white" : "ink"} bold>{`${formatNumber(value)} %`}</Label>
            </Appear>
            <Appear delay={start} y={0}>
              <Label x={cx} y={base + 34} size={25} anchor="middle" bold>{r.label[0]}</Label>
              <Label x={cx} y={base + 64} size={23} anchor="middle">{r.label[1]}</Label>
              <Label x={cx} y={base + 96} size={22} anchor="middle" tone="muted">{detail(r)}</Label>
            </Appear>
          </g>
        );
      })}
    </Svg>
  );
}
