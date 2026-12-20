import type { ReactNode } from "react";
import { WordReveal } from "@/components/motion/WordReveal";

type Props = { title: string; children: ReactNode; className?: string; onDark?: boolean };

/** Standard slide: a full-sentence title, then the body (1440 x ~620 px available). */
export function SlideFrame({ title, children, className = "", onDark }: Props) {
  return (
    <div className="absolute inset-0 grid grid-rows-[auto_minmax(0,1fr)] gap-[36px] px-[80px] pt-[60px] pb-[84px]">
      <h2 className={`wide max-w-[1400px] text-title font-bold text-balance ${onDark ? "text-white" : "text-teal"}`}>
        <WordReveal text={title} />
      </h2>
      <div className={`min-h-0 text-copy ${className}`}>{children}</div>
    </div>
  );
}
