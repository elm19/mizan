"use client";

import { animate, useReducedMotion } from "motion/react";
import { useEffect, useRef } from "react";
import { formatNumber } from "@/lib/typography";
import { EASE } from "./timing";

type Props = {
  value: number;
  from?: number;
  decimals?: number;
  delay?: number;
  duration?: number;
  className?: string;
};

/** A number that runs from `from` to `value`. Can also count down. */
export function CountUp({ value, from = 0, decimals = 0, delay = 0, duration = 1.2, className }: Props) {
  const ref = useRef<HTMLSpanElement>(null);
  const reduced = useReducedMotion();

  useEffect(() => {
    const el = ref.current;
    if (!el || reduced) return;
    el.textContent = formatNumber(from, decimals);
    const run = animate(from, value, {
      delay,
      duration,
      ease: EASE,
      onUpdate: (v) => (el.textContent = formatNumber(v, decimals)),
    });
    return () => {
      run.stop();
      el.textContent = formatNumber(value, decimals);
    };
  }, [value, from, decimals, delay, duration, reduced]);

  return (
    <span ref={ref} className={`tabular-nums ${className ?? ""}`}>
      {formatNumber(value, decimals)}
    </span>
  );
}
