import type { ReactNode } from "react";
import { Reveal } from "@/components/motion/Reveal";

/** A quoted question or message, as it appears to the buyer. */
export function Callout({ children, delay, className = "" }: { children: ReactNode; delay?: number; className?: string }) {
  return (
    <Reveal from="scale" delay={delay} className={`rounded-[12px] border-[3px] border-gold bg-gold-pale font-semibold ${className}`}>
      {children}
    </Reveal>
  );
}
