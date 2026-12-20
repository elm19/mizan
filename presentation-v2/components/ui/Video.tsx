"use client";

import { useIsPresent } from "motion/react";
import { useEffect, useRef, useState } from "react";
import { Reveal } from "@/components/motion/Reveal";
import { BODY } from "@/components/motion/timing";

type Props = {
  /** Path under `public/`. */
  src: string;
  label: string;
  width: number;
  height: number;
  delay?: number;
};

/** A silent clip: a click plays or pauses it, a corner button enlarges it, and leaving the slide stops it. */
export function Video({ src, label, width, height, delay = BODY }: Props) {
  const frame = useRef<HTMLDivElement>(null);
  const playButton = useRef<HTMLButtonElement>(null);
  const ref = useRef<HTMLVideoElement>(null);
  const [ready, setReady] = useState(false);
  const [playing, setPlaying] = useState(false);
  const isPresent = useIsPresent();

  // The outgoing slide stays on screen for a moment: stop without waiting for it to unmount.
  useEffect(() => {
    if (!isPresent) ref.current?.pause();
  }, [isPresent]);

  const toggle = () => {
    const video = ref.current!;
    if (!video.paused) video.pause();
    else video.play().catch(() => {}); // Rejected when the slide changes before playback starts.
  };

  const toggleFullscreen = () => {
    // When the deck is full screen too, leaving the video goes back to the deck.
    if (document.fullscreenElement === frame.current) document.exitFullscreen();
    else frame.current!.requestFullscreen().catch(() => {}); // Refused by the browser: the video stays as it is.
    playButton.current?.focus(); // The space bar keeps playing and pausing.
  };

  return (
    <Reveal delay={delay} className="relative overflow-hidden rounded-[10px] shadow-[0_18px_40px_-22px_rgb(15_95_107/0.45)]" style={{ width, height }}>
      <div ref={frame} className="group absolute inset-0 bg-night">
        {/* Visible through the empty player as long as the file is missing. */}
        {!ready && (
          <p className="absolute inset-0 grid place-content-center text-center text-note text-white/70">
            Vidéo absente. Fichier attendu :<b className="text-white">public{src}</b>
          </p>
        )}
        <button ref={playButton} type="button" onClick={toggle} disabled={!ready} aria-label={`${playing ? "Mettre en pause" : "Lancer"} : ${label}`} className="absolute inset-0 grid place-items-center outline-none">
          <video
            ref={ref} src={src} muted playsInline preload="auto"
            onLoadedMetadata={() => setReady(true)}
            onPlay={() => setPlaying(true)}
            onPause={() => setPlaying(false)}
            className="absolute inset-0 size-full object-contain"
          />
          {ready && !playing && (
            <span className="relative grid size-[110px] place-items-center rounded-full bg-gold shadow-lg">
              <svg width="44" height="50" viewBox="0 0 44 50" className="ml-[10px]" aria-hidden><path d="M0 0L44 25L0 50z" fill="#fff" /></svg>
            </span>
          )}
        </button>
        {ready && (
          // Hidden while the clip plays, until the pointer is over it.
          <button
            type="button" onClick={toggleFullscreen} aria-label="Vidéo en plein écran, ou retour à la diapositive"
            className={`absolute right-[16px] bottom-[16px] grid size-[56px] place-items-center rounded-[10px] bg-night/75 transition-opacity hover:bg-teal focus-visible:opacity-100 focus-visible:outline-2 focus-visible:outline-gold ${playing ? "opacity-0 group-hover:opacity-100" : ""}`}
          >
            <svg width="28" height="28" viewBox="0 0 28 28" fill="none" stroke="#fff" strokeWidth={3} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="M3 10V3H10M18 3H25V10M25 18V25H18M10 25H3V18" />
            </svg>
          </button>
        )}
      </div>
    </Reveal>
  );
}
