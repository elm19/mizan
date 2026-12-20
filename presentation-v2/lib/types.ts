import type { ComponentType } from "react";

/**
 * A spoken paragraph, a `{ cue }` (what to point at while speaking), or a `{ jury }`:
 * kept for the questions, so not spoken and not counted in the speaking time.
 */
export type Note = string | { cue: string } | { jury: string };

export type ModuleId = "mizan" | "copilot";

export type SlideDef = {
  /** Unique and stable: used as a React key. */
  id: string;
  /** Short name, shown in the presenter window. */
  label: string;
  /** Which side of the balance the slide belongs to. Omit for slides about both. */
  module?: ModuleId;
  /** What the teal panel does behind the slide. Default: the progress bar. */
  backdrop?: "cover" | "bar" | "full";
  notes: Note[];
  Content: ComponentType;
};
