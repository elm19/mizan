import type { ReactNode } from "react";

/** An <svg> drawn at canvas scale, with the arrowhead used by <Wire>. */
export function Svg({ width, height, children, className = "" }: { width: number; height: number; children: ReactNode; className?: string }) {
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} className={`block overflow-visible ${className}`}>
      {children}
    </svg>
  );
}

type LabelProps = {
  x: number;
  y: number;
  children: ReactNode;
  size?: number;
  anchor?: "start" | "middle" | "end";
  tone?: "ink" | "muted" | "white";
  bold?: boolean;
};

const TONES = { ink: "fill-ink", muted: "fill-muted", white: "fill-white" };

export function Label({ x, y, children, size = 22, anchor = "start", tone = "ink", bold }: LabelProps) {
  return (
    <text x={x} y={y} fontSize={size} textAnchor={anchor} className={`${TONES[tone]} ${bold ? "font-bold" : ""}`}>
      {children}
    </text>
  );
}
