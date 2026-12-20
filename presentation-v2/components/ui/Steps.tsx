"use client";

import { motion } from "motion/react";
import type { ReactNode } from "react";
import { Reveal } from "@/components/motion/Reveal";
import { BODY, EASE } from "@/components/motion/timing";

export type Step = { title?: string; text: ReactNode };

/** Numbered steps joined by a line that draws itself downwards. */
export function Steps({ items, delay = BODY, pace = 0.28, className = "" }: { items: Step[]; delay?: number; pace?: number; className?: string }) {
  return (
    <ol className={className}>
      {items.map((s, i) => {
        const start = delay + i * pace;
        return (
          <li key={i} className="relative grid grid-cols-[46px_1fr] gap-[20px] pb-[20px] last:pb-0">
            {i < items.length - 1 && (
              <motion.span
                className="absolute top-[46px] bottom-0 left-[21.5px] w-[3px] origin-top bg-teal-mid"
                initial={{ scaleY: 0 }}
                animate={{ scaleY: 1 }}
                transition={{ duration: pace, ease: "linear", delay: start + 0.1 }}
              />
            )}
            <motion.span
              className="grid size-[46px] place-items-center rounded-full bg-teal text-[23px] font-bold text-white"
              initial={{ scale: 0 }}
              animate={{ scale: 1 }}
              transition={{ type: "spring", stiffness: 380, damping: 20, delay: start }}
            >
              {i + 1}
            </motion.span>
            <Reveal from="left" delay={start + 0.05} transition={{ duration: 0.5, ease: EASE, delay: start + 0.05 }} className={s.title ? "" : "self-center"}>
              {s.title && <b className="block">{s.title}</b>}
              {s.text}
            </Reveal>
          </li>
        );
      })}
    </ol>
  );
}
