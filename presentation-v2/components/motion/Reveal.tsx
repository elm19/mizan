"use client";

import { motion, type HTMLMotionProps } from "motion/react";
import { EASE } from "./timing";

const OFFSETS = {
  up: { y: 26 },
  down: { y: -26 },
  left: { x: -36 },
  right: { x: 36 },
  scale: { scale: 0.9 },
  none: {},
};

type Props = HTMLMotionProps<"div"> & { delay?: number; from?: keyof typeof OFFSETS };

/** Fades and slides its content in when the slide opens. */
export function Reveal({ delay = 0, from = "up", ...props }: Props) {
  return (
    <motion.div
      initial={{ opacity: 0, ...OFFSETS[from] }}
      animate={{ opacity: 1, x: 0, y: 0, scale: 1 }}
      transition={{ duration: 0.6, ease: EASE, delay }}
      {...props}
    />
  );
}
