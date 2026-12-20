import type { ReactNode } from "react";
import { Reveal } from "@/components/motion/Reveal";
import { BODY, STEP } from "@/components/motion/timing";

export type Point = { title: string; text: ReactNode };

/** The "bold heading + one sentence" list used beside most figures. */
export function Points({ items, delay = BODY, className = "" }: { items: Point[]; delay?: number; className?: string }) {
  return (
    <div className={`grid content-start gap-[24px] ${className}`}>
      {items.map((p, i) => (
        <Reveal key={p.title} from="right" delay={delay + i * STEP * 1.6}>
          <h3 className="mb-[3px] text-lead leading-[1.25] font-bold text-teal">{p.title}</h3>
          <p>{p.text}</p>
        </Reveal>
      ))}
    </div>
  );
}
