import type { Note } from "@/lib/types";
import { french } from "@/lib/typography";

/** The speech of a slide. Cues ("point at the curve") and answers kept for the jury stand out from what is said. */
export function NotesText({ notes, dark, className = "" }: { notes: Note[]; dark?: boolean; className?: string }) {
  const cue = dark ? "bg-[#33301f] text-[#f0c069]" : "bg-gold-pale text-[#7a5208]";
  const jury = dark ? "border-[#4a666c] text-[#a9bdc1]" : "border-context text-muted";
  return (
    <div className={`space-y-[0.8em] ${className}`}>
      {notes.map((n, i) =>
        typeof n === "string" ? (
          <p key={i}>{french(n)}</p>
        ) : "jury" in n ? (
          <p key={i} className={`break-inside-avoid border-l-[3px] pl-[0.7em] text-[0.85em] leading-[1.45] ${jury}`}>
            <b>{french("Si le jury demande : ")}</b>
            {french(n.jury)}
          </p>
        ) : (
          <p key={i} className={`break-inside-avoid rounded-md px-[0.7em] py-[0.45em] text-[0.85em] leading-[1.45] ${cue}`}>
            {french(n.cue)}
          </p>
        ),
      )}
    </div>
  );
}
