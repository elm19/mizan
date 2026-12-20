"use client";

import { motion } from "motion/react";
import Image, { type StaticImageData } from "next/image";
import { Reveal } from "@/components/motion/Reveal";
import { BODY, EASE } from "@/components/motion/timing";

type Box = { x: number; y: number; w: number; h: number };

type Props = {
  src: string | StaticImageData;
  alt: string;
  /** Native size of the file. */
  natural: [number, number];
  /** Size of the window on the slide. */
  width: number;
  height: number;
  /** Width the whole screenshot is drawn at, and how far it is shifted up. */
  imageWidth: number;
  top?: number;
  /** Area to outline after the reveal, in window pixels. */
  focus?: Box;
  delay?: number;
};

/** A cropped screenshot, with an optional outline that points at one area. */
export function Screenshot({ src, alt, natural, width, height, imageWidth, top = 0, focus, delay = BODY }: Props) {
  return (
    <Reveal
      delay={delay}
      className="relative overflow-hidden rounded-[10px] border border-line bg-[#f8f9fa] shadow-[0_18px_40px_-22px_rgb(15_95_107/0.45)]"
      style={{ width, height }}
    >
      <motion.div
        className="absolute left-0"
        initial={{ top: top + 26 }}
        animate={{ top }}
        transition={{ duration: 1.4, ease: EASE, delay }}
        style={{ width: imageWidth }}
      >
        <Image src={src} alt={alt} width={natural[0]} height={natural[1]} unoptimized loading="eager" className="block h-auto w-full max-w-none" />
      </motion.div>
      {focus && (
        <motion.div
          className="absolute rounded-[8px] border-[4px] border-gold"
          style={{ left: focus.x, top: focus.y, width: focus.w, height: focus.h }}
          initial={{ opacity: 0, scale: 1.25 }}
          animate={{ opacity: 1, scale: 1 }}
          transition={{ duration: 0.6, ease: EASE, delay: delay + 1 }}
        />
      )}
    </Reveal>
  );
}
