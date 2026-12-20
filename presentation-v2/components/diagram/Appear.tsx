"use client";

import { motion } from "motion/react";
import type { ReactNode } from "react";
import { EASE } from "@/components/motion/timing";

/** Reveal, for SVG groups. */
export function Appear({ delay = 0, y = 14, scale = 1, children }: { delay?: number; y?: number; scale?: number; children: ReactNode }) {
  return (
    <motion.g initial={{ opacity: 0, y, scale }} animate={{ opacity: 1, y: 0, scale: 1 }} transition={{ duration: 0.55, ease: EASE, delay }}>
      {children}
    </motion.g>
  );
}
