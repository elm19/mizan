import type { Note } from "./types";

const WORDS_PER_MINUTE = 140;

export function speechMinutes(notes: Note[]) {
  const text = notes.map((n) => (typeof n === "string" ? n : "cue" in n ? n.cue : "")).join(" ");
  return text.trim().split(/\s+/).length / WORDS_PER_MINUTE;
}

export function formatDuration(minutes: number) {
  const s = Math.round((minutes * 60) / 5) * 5;
  if (s < 60) return `${s} s`;
  const rest = s % 60;
  return `${Math.floor(s / 60)} min${rest ? ` ${String(rest).padStart(2, "0")}` : ""}`;
}
