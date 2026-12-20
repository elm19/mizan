"use client";

import { motion } from "motion/react";
import { slides } from "@/slides";

/**
 * One teal panel for the whole deck. It is the right half of the cover, shrinks
 * into the progress bar, and fills the canvas again on the last slide.
 */
export function Backdrop({ index }: { index: number }) {
  const { backdrop = "bar", module } = slides[index];
  const teal = "#0f5f6b";
  const shape = {
    cover: { left: 1010, top: 0, width: 590, height: 900, backgroundColor: teal },
    full: { left: 0, top: 0, width: 1600, height: 900, backgroundColor: teal },
    bar: {
      left: 0,
      top: 892,
      width: (1600 * index) / (slides.length - 1),
      height: 8,
      backgroundColor: module === "copilot" ? "#c98a1b" : teal,
    },
  }[backdrop];

  return (
    <>
      <div className="absolute inset-x-0 bottom-0 h-[8px] bg-teal-pale" />
      <motion.div className="absolute" initial={false} animate={shape} transition={{ duration: 0.75, ease: [0.65, 0, 0.2, 1] }} />
    </>
  );
}
