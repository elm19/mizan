"use client";

import { AnimatePresence, motion, MotionConfig } from "motion/react";
import { useLayoutEffect, useRef } from "react";
import type { DeckState } from "@/lib/deck-store";
import { slides } from "@/slides";
import { Backdrop } from "./Backdrop";
import { SlideContent } from "./SlideContent";
import { SlideFooter } from "./SlideFooter";

const slideMotion = {
  enter: (direction: number) => ({ opacity: 0, x: 70 * direction }),
  center: { opacity: 1, x: 0, transition: { duration: 0.5, ease: [0.22, 1, 0.36, 1] as const, delay: 0.12 } },
  exit: (direction: number) => ({ opacity: 0, x: -70 * direction, transition: { duration: 0.22 } }),
};

/** The 1600 x 900 canvas, scaled to whatever room it is given. */
export function Stage({ deck: { index, direction }, margin }: { deck: DeckState; margin: number }) {
  const ref = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const el = ref.current!;
    const fit = () => {
      const k = Math.min((el.clientWidth - margin) / 1600, (el.clientHeight - margin) / 900);
      el.style.setProperty("--k", String(Math.max(k, 0.05)));
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(el);
    return () => observer.disconnect();
  }, [margin]);

  return (
    <MotionConfig reducedMotion="user">
      <div ref={ref} className="relative size-full overflow-hidden">
        <div
          className="absolute top-1/2 left-1/2 h-[900px] w-[1600px] overflow-hidden bg-white"
          style={{ transform: "translate(-50%, -50%) scale(var(--k))" }}
        >
          <Backdrop index={index} />
          <AnimatePresence custom={direction} initial={false}>
            <motion.div
              key={slides[index].id}
              className="absolute inset-0"
              custom={direction}
              variants={slideMotion}
              initial="enter"
              animate="center"
              exit="exit"
            >
              <SlideContent slide={slides[index]} />
            </motion.div>
          </AnimatePresence>
          <SlideFooter index={index} />
        </div>
      </div>
    </MotionConfig>
  );
}
