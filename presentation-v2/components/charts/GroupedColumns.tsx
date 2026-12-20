"use client";

import { motion } from "motion/react";
import { Appear } from "@/components/diagram/Appear";
import { Label, Svg } from "@/components/diagram/Svg";
import { BODY, EASE } from "@/components/motion/timing";
import { formatNumber } from "@/lib/typography";
import { barUp } from "./shapes";

type Props = {
  series: { label: string; color: string }[];
  groups: { label: string; values: number[] }[];
  unit: string;
  width: number;
  height: number;
  max: number;
  /** Seconds between two groups: leave the time to comment on each. */
  groupPace?: number;
  delay?: number;
};

/** Columns side by side, grouped. The lowest value of each group is in bold. */
export function GroupedColumns({ series, groups, unit, width, height, max, groupPace = 0.45, delay = BODY }: Props) {
  const base = height - 46;
  const groupWidth = width / groups.length;
  const bar = 78;
  const gap = 4;
  const total = series.length * bar + (series.length - 1) * gap;
  return (
    <Svg width={width} height={height}>
      {groups.map((g, i) => {
        const x0 = i * groupWidth + (groupWidth - total) / 2;
        const best = Math.min(...g.values);
        return (
          <g key={g.label}>
            {g.values.map((v, j) => {
              const x = x0 + j * (bar + gap);
              const h = (v / max) * (base - 38);
              const start = delay + i * groupPace + j * 0.1;
              return (
                <g key={j}>
                  <motion.path
                    fill={series[j].color}
                    data-tip={`${g.label}, ${series[j].label} : ${formatNumber(v, 2)} ${unit}`}
                    initial={{ d: barUp(x, base - 5, bar, 5) }}
                    animate={{ d: barUp(x, base - h, bar, h) }}
                    transition={{ duration: 0.9, ease: EASE, delay: start }}
                  />
                  <Appear delay={start + 0.5} y={10}>
                    <Label x={x + bar / 2} y={base - h - 10} size={23} anchor="middle" bold={v === best}>
                      {formatNumber(v, 2)}
                    </Label>
                  </Appear>
                </g>
              );
            })}
            <Appear delay={delay + i * groupPace} y={0}>
              <Label x={x0 + total / 2} y={height - 12} size={24} anchor="middle">
                {g.label}
              </Label>
            </Appear>
          </g>
        );
      })}
      <path d={`M0 ${base}H${width}`} stroke="var(--color-context)" />
    </Svg>
  );
}
