"use client";

import { motion } from "motion/react";
import { Balance } from "@/components/diagram/Balance";
import { slides } from "@/slides";

const TILT = { mizan: -13, copilot: 13 };

/** The small balance leans towards the module being discussed, and is level for both. */
export function SlideFooter({ index }: { index: number }) {
  const { module, backdrop } = slides[index];
  const dark = backdrop === "full";
  const active = dark ? "text-white" : "text-ink";
  const idle = "text-context";
  const line = dark ? "#fff" : "#16292e";
  return (
    <motion.div
      className="absolute inset-x-[80px] bottom-[24px] flex items-end justify-between text-[20px] transition-colors duration-500"
      initial={false}
      animate={{ opacity: backdrop === "cover" ? 0 : 1 }}
    >
      <div className="flex items-center gap-[14px] font-bold">
        <span className={`transition-colors duration-500 ${module === "copilot" ? idle : active}`}>Mizan</span>
        <svg width="60" height="36" viewBox="-30 -8 60 36" className="overflow-visible" aria-hidden>
          <path d="M0 0V25M-9 25H9" stroke={line} strokeWidth={2.5} strokeLinecap="round" />
          <circle r={3.5} cy={-1} fill="#c98a1b" />
          <Balance tilt={module ? TILT[module] : 0} arm={21} drop={13} pan={8} stroke={line} panColor="#c98a1b" strokeWidth={2.5} />
        </svg>
        <span className={`transition-colors duration-500 ${module === "mizan" ? idle : active}`}>Mizan Copilot</span>
      </div>
      <span className={`tabular-nums transition-colors duration-500 ${dark ? "text-white" : "text-muted"}`}>
        {index + 1} / {slides.length}
      </span>
    </motion.div>
  );
}
