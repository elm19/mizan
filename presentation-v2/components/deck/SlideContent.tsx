"use client";

import { useLayoutEffect, useRef } from "react";
import { applyFrenchTypography } from "@/lib/typography";
import type { SlideDef } from "@/lib/types";

/** The slide itself, with French typography applied to everything it contains. */
export function SlideContent({ slide }: { slide: SlideDef }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => applyFrenchTypography(ref.current!), []);
  return (
    <div ref={ref} className="absolute inset-0">
      <slide.Content />
    </div>
  );
}
