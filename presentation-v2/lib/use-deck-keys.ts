"use client";

import { useEffect, useEffectEvent } from "react";
import { slides } from "@/slides";
import { goTo, next, previous } from "./deck-store";

/** Arrow keys, space, Home and End, plus one-letter shortcuts given by the caller. */
export function useDeckKeys(shortcuts: Record<string, () => void> = {}) {
  const onKey = useEffectEvent((e: KeyboardEvent) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === " " && (e.target as HTMLElement).tagName === "BUTTON") return;
    const action =
      {
        ArrowRight: next,
        PageDown: next,
        " ": next,
        ArrowLeft: previous,
        PageUp: previous,
        Home: () => goTo(0),
        End: () => goTo(slides.length - 1),
      }[e.key] ?? shortcuts[e.key.toLowerCase()];
    if (!action) return;
    e.preventDefault();
    action();
  });
  useEffect(() => {
    const listener = (e: KeyboardEvent) => onKey(e);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, []);
}
