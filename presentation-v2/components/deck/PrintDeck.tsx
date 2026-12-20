"use client";

import { MotionGlobalConfig } from "motion/react";
import { slides } from "@/slides";
import { Backdrop } from "./Backdrop";
import { NotesText } from "./NotesText";
import { SlideContent } from "./SlideContent";
import { SlideFooter } from "./SlideFooter";

// Only this route imports this file: every figure is shown in its final state.
MotionGlobalConfig.skipAnimations = true;

/** All slides, one per page, with the speech underneath. Use the browser's print command. */
export function PrintDeck() {
  return (
    <main>
      {slides.map((slide, i) => (
        <section key={slide.id} className="relative h-[1358px] w-[1600px] break-after-page overflow-hidden last:break-after-auto bg-white">
          <div className="relative h-[900px] overflow-hidden">
            <Backdrop index={i} />
            <SlideContent slide={slide} />
            <SlideFooter index={i} />
          </div>
          <div className="h-[458px] overflow-hidden border-t-2 border-teal px-[80px] py-[24px]">
            <NotesText notes={slide.notes} className="columns-2 gap-[50px] text-[19px] leading-[1.48]" />
          </div>
        </section>
      ))}
    </main>
  );
}
