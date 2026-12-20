"use client";

import { useEffect, useRef, useState } from "react";
import { next, previous, useDeck } from "@/lib/deck-store";
import { formatDuration, speechMinutes } from "@/lib/duration";
import { useDeckKeys } from "@/lib/use-deck-keys";
import { slides } from "@/slides";
import { NotesText } from "./NotesText";

const total = Math.round(slides.reduce((sum, s) => sum + speechMinutes(s.notes), 0));
const two = (n: number) => String(n).padStart(2, "0");

/** Second window for the speaker: timer, speech, next slide. Stays in step with the deck. */
export function Presenter() {
  const deck = useDeck();
  const startedAt = useRef(0);
  const [seconds, setSeconds] = useState(0);
  useDeckKeys();

  useEffect(() => {
    startedAt.current = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - startedAt.current) / 1000)), 500);
    return () => clearInterval(timer);
  }, []);

  const index = deck?.index;
  useEffect(() => {
    // Braces matter: recent browsers return a promise from scrollTo.
    window.scrollTo(0, 0);
  }, [index]);

  const reset = () => {
    startedAt.current = Date.now();
    setSeconds(0);
  };

  if (index === undefined) return <div className="fixed inset-0 bg-night" />;
  const slide = slides[index];
  const button = "rounded-md bg-[#22393f] px-3.5 py-2 text-[16px] hover:bg-[#2c444a] focus-visible:outline-2 focus-visible:outline-gold";

  return (
    <div className="min-h-full bg-night text-[#f2f7f7]">
      <div className="mx-auto max-w-[1000px] px-8 pt-6 pb-24">
        <header className="flex flex-wrap items-baseline gap-x-6 gap-y-3 text-[20px] whitespace-nowrap text-[#a9bdc1] tabular-nums">
          <b className="text-[38px] font-bold text-white">{two(Math.floor(seconds / 60))}:{two(seconds % 60)}</b>
          <span>Diapositive {index + 1} sur {slides.length}</span>
          <span>environ {formatDuration(speechMinutes(slide.notes))} (total {total} min)</span>
          <span className="ml-auto flex gap-2.5">
            <button type="button" className={button} onClick={previous}>Précédente</button>
            <button type="button" className={button} onClick={next}>Suivante</button>
            <button type="button" className={button} onClick={reset}>Remettre à zéro</button>
          </span>
        </header>
        <p className="my-5 text-[24px] leading-[1.3] font-bold text-[#f0c069]">{slide.label}</p>
        <NotesText key={slide.id} notes={slide.notes} dark className="text-[29px] leading-[1.55]" />
        <p className="mt-7 border-t border-[#2c444a] pt-3.5 text-[19px] text-[#a9bdc1]">
          {index + 1 < slides.length ? `Ensuite : ${slides[index + 1].label}` : "Dernière diapositive"}
        </p>
      </div>
    </div>
  );
}
