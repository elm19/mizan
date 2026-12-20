"use client";

import { useState, useSyncExternalStore, type ReactNode } from "react";
import { Tooltip } from "@/components/ui/Tooltip";
import { next, previous, useDeck } from "@/lib/deck-store";
import { formatDuration, speechMinutes } from "@/lib/duration";
import { useDeckKeys } from "@/lib/use-deck-keys";
import { slides } from "@/slides";
import { NotesText } from "./NotesText";
import { Stage } from "./Stage";

const subscribeFullscreen = (cb: () => void) => {
  document.addEventListener("fullscreenchange", cb);
  return () => document.removeEventListener("fullscreenchange", cb);
};

const toggleFullscreen = () => {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen();
};
const openPresenter = () => window.open(`/presenter${window.location.hash}`, "mizan-presenter", "width=980,height=760");
const openPrint = () => window.open("/print", "mizan-print");

export function Deck() {
  const deck = useDeck();
  const [notesOpen, setNotesOpen] = useState(true);
  const fullscreen = useSyncExternalStore(subscribeFullscreen, () => !!document.fullscreenElement, () => false);
  const toggleNotes = () => setNotesOpen((v) => !v);

  useDeckKeys({ t: toggleNotes, f: toggleFullscreen, o: openPresenter, p: openPrint });

  if (!deck) return <div className="fixed inset-0 bg-night" />;

  const slide = slides[deck.index];
  const showNotes = notesOpen && !fullscreen;

  return (
    <div className={`fixed inset-0 flex flex-col ${showNotes ? "bg-[#cfdadc]" : "bg-night"}`}>
      <div className="flex min-h-0 flex-1 max-lg:flex-col">
        <main className={`min-w-0 ${showNotes ? "max-lg:aspect-video max-lg:flex-none" : ""} flex-1`}>
          <Stage deck={deck} margin={fullscreen ? 0 : 24} />
        </main>
        {showNotes && (
          <aside key={slide.id} className="w-[430px] flex-none overflow-auto border-l border-[#b9c8cb] bg-[#f7fafa] px-7 pt-6 pb-8 max-lg:w-full max-lg:flex-1 max-lg:border-t max-lg:border-l-0">
            <h3 className="mb-3.5 flex items-baseline justify-between text-[17px] font-bold text-teal">
              À dire
              <span className="text-[14.5px] font-normal text-muted">environ {formatDuration(speechMinutes(slide.notes))}</span>
            </h3>
            <NotesText notes={slide.notes} className="text-[18px] leading-[1.6]" />
          </aside>
        )}
      </div>
      {!fullscreen && (
        <nav aria-label="Commandes de la présentation" className="flex h-[52px] flex-none items-center gap-2 bg-ink px-3.5 text-[15px] text-[#e3eced]">
          <NavButton onClick={previous} label="Diapositive précédente">Précédente</NavButton>
          <span className="min-w-[66px] text-center tabular-nums">{deck.index + 1} / {slides.length}</span>
          <NavButton onClick={next} label="Diapositive suivante">Suivante</NavButton>
          <span className="flex-1" />
          <NavButton onClick={toggleNotes} shortcut="T">Texte à dire</NavButton>
          <NavButton onClick={openPresenter} shortcut="O" wide>Fenêtre orateur</NavButton>
          <NavButton onClick={openPrint} shortcut="P" wide>Imprimer</NavButton>
          <NavButton onClick={toggleFullscreen} shortcut="F">Plein écran</NavButton>
        </nav>
      )}
      <Tooltip />
    </div>
  );
}

type NavButtonProps = { onClick: () => void; children: ReactNode; label?: string; shortcut?: string; wide?: boolean };

/** `wide` buttons are hidden on small screens. */
function NavButton({ onClick, children, label, shortcut, wide }: NavButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      className={`rounded-md px-3 py-2 whitespace-nowrap hover:bg-[#2c444a] focus-visible:outline-2 focus-visible:outline-gold ${wide ? "max-lg:hidden" : ""}`}
    >
      {children}
      {shortcut && <kbd className="ml-1.5 font-sans text-[13px] text-[#9db2b7] max-lg:hidden">{shortcut}</kbd>}
    </button>
  );
}
