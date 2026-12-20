"use client";

import { useSyncExternalStore } from "react";
import { slides } from "@/slides";

/**
 * Current slide, shared by the deck and the presenter window.
 * The URL hash (#5) keeps the position on reload; a BroadcastChannel keeps
 * every open window of the deck on the same slide.
 */
export type DeckState = { index: number; direction: 1 | -1 };

let state: DeckState | null = null;
let channel: BroadcastChannel | null = null;
const listeners = new Set<() => void>();

const clamp = (i: number) => Math.min(slides.length - 1, Math.max(0, i));
const fromHash = () => clamp((parseInt(window.location.hash.slice(1), 10) || 1) - 1);

function getState() {
  return (state ??= { index: fromHash(), direction: 1 });
}

function set(index: number) {
  const current = getState();
  const next = clamp(index);
  if (next === current.index) return;
  state = { index: next, direction: next > current.index ? 1 : -1 };
  window.history.replaceState(window.history.state, "", `#${next + 1}`);
  listeners.forEach((l) => l());
}

export function goTo(index: number) {
  set(index);
  channel?.postMessage(getState().index);
}
export const next = () => goTo(getState().index + 1);
export const previous = () => goTo(getState().index - 1);

const onHashChange = () => goTo(fromHash());

function subscribe(listener: () => void) {
  if (listeners.size === 0) {
    channel = new BroadcastChannel("mizan-deck");
    channel.onmessage = (e: MessageEvent<number>) => set(e.data);
    window.addEventListener("hashchange", onHashChange);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      channel?.close();
      channel = null;
      window.removeEventListener("hashchange", onHashChange);
    }
  };
}

/** `null` while rendering on the server: the slide is only known in the browser. */
export function useDeck(): DeckState | null {
  return useSyncExternalStore(subscribe, getState, () => null);
}
