import Image from "next/image";
import { Balance } from "@/components/diagram/Balance";
import { Reveal } from "@/components/motion/Reveal";
import { WordReveal } from "@/components/motion/WordReveal";
import type { SlideDef } from "@/lib/types";

const credits = [
  { role: "Réalisé par", lines: ["El Majdi Walid", "Marc Thierry Nankouli"] },
  { role: "Encadré par", lines: ["M. Hosni"] },
  { role: "Module IA513", lines: ["Projet d'Expertise", "2026-2027"] },
];

function Content() {
  return (
    <>
      <div className="absolute inset-y-0 left-0 flex w-[1010px] flex-col pt-[60px] pr-[50px] pb-[64px] pl-[90px]">
        <Reveal from="none" delay={0.1}>
          <Image src="/images/logo.png" alt="École Nationale Supérieure d'Arts et Métiers" width={1289} height={549} unoptimized loading="eager" className="-mt-[24px] -ml-[14px] w-[430px]" />
        </Reveal>
        <h1 className="mt-[40px] text-[104px] leading-[1.04] font-extrabold tracking-[-0.035em] text-teal [font-stretch:118%]">
          <span className="block"><WordReveal text="Mizan et" delay={0.25} step={0.08} /></span>
          <span className="block"><WordReveal text="Mizan Copilot" delay={0.4} step={0.08} /></span>
        </h1>
        <Reveal delay={0.7} className="mt-[26px] max-w-[800px] text-[38px] leading-[1.25] font-semibold">
          Décider des commandes d&apos;achat et interroger ses données, dans Odoo 20
        </Reveal>
        <Reveal delay={0.8} className="mt-[16px] max-w-[780px] text-[26px] leading-[1.4] text-muted">
          Prévision, apprentissage par renforcement et Text-to-SQL sécurisé
        </Reveal>
        <div className="mt-auto flex gap-[64px] text-[25px] leading-[1.4]">
          {credits.map((c, i) => (
            <Reveal key={c.role} delay={0.95 + i * 0.1}>
              <p className="text-[21px] text-muted">{c.role}</p>
              {c.lines.map((l) => <p key={l}>{l}</p>)}
            </Reveal>
          ))}
        </div>
      </div>

      <svg className="absolute top-0 left-[1010px]" width="590" height="900" viewBox="0 0 590 900" aria-label="Une balance : décider d'un côté, comprendre de l'autre">
        <g transform="translate(295 250)">
          <path d="M0 0V340M-80 340H80" stroke="#fff" strokeWidth={6} strokeLinecap="round" />
          <Balance
            from={-16} delay={0.4} damping={1.6}
            arm={170} drop={138} pan={54}
            stroke="#fff" panColor="var(--color-gold-light)"
            left={<PanLabel>Décider</PanLabel>}
            right={<PanLabel>Comprendre</PanLabel>}
          />
          <circle cy={-14} r={16} fill="var(--color-gold-light)" />
        </g>
        <text x={295} y={740} textAnchor="middle" lang="ar" className="fill-white font-arabic text-[96px] font-semibold">ميزان</text>
      </svg>
    </>
  );
}

const PanLabel = ({ children }: { children: string }) => (
  <text y={88} textAnchor="middle" fontSize={30} className="fill-white font-semibold">{children}</text>
);

export const cover: SlideDef = {
  id: "cover",
  label: "Mizan",
  backdrop: "cover",
  Content,
  notes: [
    "Bonjour à toutes et à tous, et merci de votre présence. Je m'appelle Walid El Majdi. Je vous présente Mizan et Mizan Copilot, le projet que j'ai réalisé avec Marc Thierry Nankouli, sous l'encadrement de M. Hosni, dans le cadre du module IA513.",
    "Mizan est un mot arabe qui veut dire « la balance ». Notre projet a lui aussi deux plateaux, et ils comptent autant l'un que l'autre : un module qui aide à décider des commandes, et un module qui aide à comprendre les données.",
    "Je vais poser le problème, présenter chaque module avec ses résultats, puis dire ce que les deux ont en commun.",
  ],
};
