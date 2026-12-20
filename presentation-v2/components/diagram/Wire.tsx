"use client";

import { motion } from "motion/react";
import { useId } from "react";

type Props = {
  d: string;
  delay?: number;
  duration?: number;
  /** Arrowheads. */
  ends?: "end" | "both" | "none";
  /** Dots that travel along the wire. "both" sends one each way. */
  flow?: "forward" | "both" | false;
  flowDelay?: number;
  color?: string;
};

/** A connection that draws itself, then optionally carries moving dots. */
export function Wire({ d, delay = 0, duration = 0.5, ends = "end", flow = false, flowDelay = 0, color = "var(--color-wire)" }: Props) {
  const id = useId();
  const dots = flow === "both" ? ["normal", "reverse"] : flow ? ["normal"] : [];
  return (
    <g fill="none" stroke={color} strokeWidth={2.5}>
      <marker id={id} viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
        <path d="M0 0L10 5L0 10z" fill={color} stroke="none" />
      </marker>
      <motion.path d={d} initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration, ease: "easeInOut", delay }} />
      {ends !== "none" && (
        <motion.path
          d={d}
          markerEnd={`url(#${id})`}
          markerStart={ends === "both" ? `url(#${id})` : undefined}
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ duration: 0.2, delay: delay + duration * 0.9 }}
        />
      )}
      {dots.map((direction, i) => (
        <path
          key={direction}
          d={d}
          pathLength={100}
          className="animate-flow stroke-gold"
          strokeWidth={10}
          strokeLinecap="round"
          strokeDasharray="0 100"
          style={{ animationDirection: direction, animationDelay: `${delay + duration + flowDelay + i * 1.3}s`, animationFillMode: "backwards" }}
        />
      ))}
    </g>
  );
}
