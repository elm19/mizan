"use client";

import { motion } from "motion/react";
import { Fragment } from "react";
import { french } from "@/lib/typography";
import { EASE } from "./timing";

/** Words rise one after the other from behind a mask. */
export function WordReveal({ text, delay = 0, step = 0.025 }: { text: string; delay?: number; step?: number }) {
  // Split on plain spaces only: non-breaking ones must keep their words together.
  return french(text)
    .split(" ")
    .map((word, i) => (
      <Fragment key={i}>
        {i > 0 && " "}
        <span className="-my-[0.15em] inline-block overflow-hidden py-[0.15em] align-bottom">
          <motion.span
            className="inline-block"
            initial={{ y: "115%" }}
            animate={{ y: 0 }}
            transition={{ duration: 0.65, ease: EASE, delay: delay + i * step }}
          >
            {word}
          </motion.span>
        </span>
      </Fragment>
    ));
}
