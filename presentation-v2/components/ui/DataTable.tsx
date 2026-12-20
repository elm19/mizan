"use client";

import { motion } from "motion/react";
import type { ReactNode } from "react";
import { BODY, EASE, STEP } from "@/components/motion/timing";

type Props = { head: ReactNode[]; rows: ReactNode[][]; delay?: number; className?: string };

/** First column left-aligned, the others right-aligned. Wrap a cell in <Best> to highlight it. */
export function DataTable({ head, rows, delay = BODY, className = "" }: Props) {
  return (
    <table className={`w-full border-collapse tabular-nums ${className}`}>
      <thead>
        <tr>
          {head.map((h, i) => (
            <th
              key={i}
              className="border-b-2 border-teal pb-[12px] pl-[18px] text-right align-bottom text-note leading-[1.25] font-semibold text-muted first:pl-0 first:text-left"
            >
              {h}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, r) => (
          <motion.tr
            key={r}
            initial={{ opacity: 0, x: 28 }}
            animate={{ opacity: 1, x: 0 }}
            transition={{ duration: 0.5, ease: EASE, delay: delay + r * STEP }}
          >
            {row.map((cell, c) => (
              <td key={c} className="border-b border-line py-[14px] pl-[18px] text-right first:pl-0 first:text-left">
                {cell}
              </td>
            ))}
          </motion.tr>
        ))}
      </tbody>
    </table>
  );
}

export const Best = ({ children }: { children: ReactNode }) => <b className="text-teal">{children}</b>;
