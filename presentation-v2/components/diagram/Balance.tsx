"use client";

import { motion, useReducedMotion, useSpring, useTransform } from "motion/react";
import { useEffect, type ReactNode } from "react";

type Props = {
  /** Degrees. Negative: the left pan goes down. */
  tilt?: number;
  /** Where the beam starts before it swings to `tilt`. */
  from?: number;
  delay?: number;
  /** Half-length of the beam, length of the strings, half-width of a pan. */
  arm: number;
  drop: number;
  pan: number;
  /** Lower damping: it swings longer before it settles. */
  damping?: number;
  stroke: string;
  panColor: string;
  strokeWidth?: number;
  /** Content sitting on each pan, drawn around its centre (0,0). */
  left?: ReactNode;
  right?: ReactNode;
};

/**
 * The balance ("mizan") that runs through the deck. Its pivot is at (0,0):
 * place it with a <g transform="translate(...)">. The pans stay vertical.
 */
export function Balance({ tilt = 0, from = 0, delay = 0, arm, drop, pan, damping = 5, stroke, panColor, strokeWidth = 6, left, right }: Props) {
  const reduced = useReducedMotion();
  const angle = useSpring(from, { stiffness: 40, damping, mass: 1 });

  useEffect(() => {
    if (reduced) return angle.jump(tilt);
    const t = setTimeout(() => angle.set(tilt), delay * 1000);
    return () => clearTimeout(t);
  }, [angle, tilt, delay, reduced]);

  // A positive angle lowers the right side (SVG y points down).
  const x = useTransform(angle, (a) => arm * Math.cos((a * Math.PI) / 180));
  const y = useTransform(angle, (a) => arm * Math.sin((a * Math.PI) / 180));
  const nx = useTransform(x, (v) => -v);
  const ny = useTransform(y, (v) => -v);

  const bowl = `M${-pan} ${drop}H${pan}A${pan} ${pan * 0.86} 0 0 1 ${-pan} ${drop}z`;
  const strings = `M0 0L${-pan * 0.86} ${drop}M0 0L${pan * 0.86} ${drop}`;
  const side = (content: ReactNode) => (
    <>
      <path d={strings} stroke={stroke} strokeWidth={strokeWidth / 2} strokeLinecap="round" fill="none" />
      {content && <g transform={`translate(0 ${drop})`}>{content}</g>}
      <path d={bowl} fill={panColor} />
    </>
  );

  return (
    <g>
      <motion.line x1={nx} y1={ny} x2={x} y2={y} stroke={stroke} strokeWidth={strokeWidth} strokeLinecap="round" />
      <motion.g style={{ x: nx, y: ny }}>{side(left)}</motion.g>
      <motion.g style={{ x, y }}>{side(right)}</motion.g>
    </g>
  );
}
