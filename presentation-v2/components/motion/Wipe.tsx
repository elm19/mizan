"use client";

import { motion, type HTMLMotionProps } from "motion/react";
import { EASE } from "./timing";

const HIDDEN = { up: "inset(100% 0% 0% 0%)", right: "inset(0% 100% 0% 0%)" };

/** Uncovers its content upwards (rising from the floor) or to the right. */
export function Wipe({ delay = 0, to = "up", ...props }: HTMLMotionProps<"div"> & { delay?: number; to?: keyof typeof HIDDEN }) {
  return (
    <motion.div
      initial={{ clipPath: HIDDEN[to] }}
      animate={{ clipPath: "inset(0% 0% 0% 0%)" }}
      transition={{ duration: 0.8, ease: EASE, delay }}
      {...props}
    />
  );
}
