"use client";

import { useEffect, useRef } from "react";
import { french } from "@/lib/typography";

/** Shows the `data-tip` of whatever is under the pointer. Mounted once per window. */
export function Tooltip() {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      const el = ref.current;
      if (!el) return;
      const tip = (e.target as Element).closest?.("[data-tip]")?.getAttribute("data-tip");
      el.style.opacity = tip ? "1" : "0";
      if (!tip) return;
      el.textContent = french(tip);
      el.style.left = `${Math.min(e.clientX + 14, window.innerWidth - el.offsetWidth - 8)}px`;
      el.style.top = `${Math.max(8, e.clientY - 40)}px`;
    };
    window.addEventListener("pointermove", onMove);
    return () => window.removeEventListener("pointermove", onMove);
  }, []);
  return <div ref={ref} role="status" className="pointer-events-none fixed z-50 max-w-[300px] rounded-md bg-ink px-2.5 py-1.5 text-[15px] text-white opacity-0 transition-opacity print:hidden" />;
}
