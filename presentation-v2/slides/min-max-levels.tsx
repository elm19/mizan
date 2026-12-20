import { motion } from "motion/react";
import type { ReactNode } from "react";
import { Appear } from "@/components/diagram/Appear";
import { Label, Svg } from "@/components/diagram/Svg";
import { Wire } from "@/components/diagram/Wire";
import { Reveal } from "@/components/motion/Reveal";
import { Callout } from "@/components/ui/Callout";
import { Legend } from "@/components/ui/Legend";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

const ON_HAND = "var(--color-teal-bright)";
const WITH_ORDERS = "var(--color-gold-deep)";

/** Heights of the figure. The stock loses 187.5 px per cycle of 280 px, so the slopes must match. */
const MAX = 72.5;
const PEAK = 197.5;
const MIN = 260;
const SAFETY = 385;
const ZERO = 460;

function Content() {
  return (
    <SlideFrame title="Le Min couvre l'attente de la livraison, le Max y ajoute la demande jusqu'à la commande suivante" className="grid grid-cols-[800px_1fr] gap-[70px]">
      <div>
        <Legend className="mb-[16px]" items={[{ label: "stock en entrepôt", color: ON_HAND }, { label: "stock et commandes en cours", color: WITH_ORDERS }]} />
        <Svg width={800} height={530}>
          <Appear delay={0.4} y={0}>
            <rect x={100} y={SAFETY} width={653} height={ZERO - SAFETY} fill="var(--color-gold-pale)" />
            <Label x={426} y={431} size={23} anchor="middle">stock de sécurité</Label>
            <path d={`M100 40V${ZERO}H770`} fill="none" stroke="var(--color-context)" strokeWidth={2} />
          </Appear>
          {[{ y: MAX, name: "Max" }, { y: MIN, name: "Min" }].map((level, i) => (
            <Appear key={level.name} delay={0.6 + i * 0.15} y={0}>
              <path d={`M100 ${level.y}H770`} stroke="var(--color-wire)" strokeWidth={2.5} strokeDasharray="9 7" />
              <Label x={84} y={level.y + 9} size={28} anchor="end" bold>{level.name}</Label>
            </Appear>
          ))}
          <Curve d={`M193 ${MIN}V${MAX}L380 ${PEAK}`} color={WITH_ORDERS} delay={1.6} duration={0.8} />
          <Curve d={`M473 ${MIN}V${MAX}L660 ${PEAK}`} color={WITH_ORDERS} delay={2.1} duration={0.8} />
          <Curve d={`M100 ${PEAK}L380 ${SAFETY}V${PEAK}L660 ${SAFETY}V${PEAK}L753 ${MIN}`} color={ON_HAND} delay={0.9} duration={1.8} />
          <Appear delay={1.7} y={0}>
            <circle cx={193} cy={MIN} r={8} fill={WITH_ORDERS} />
            <circle cx={473} cy={MIN} r={8} fill={WITH_ORDERS} />
            <Label x={208} y={246} tone="muted">commande</Label>
            <Label x={392} y={350} tone="muted">livraison</Label>
          </Appear>
          <Wire d="M198 484H375" ends="both" delay={2} />
          <Wire d="M385 484H655" ends="both" delay={2.1} />
          <Appear delay={2.2} y={0}>
            <Label x={286} y={516} size={23} anchor="middle">délai de livraison</Label>
            <Label x={520} y={516} size={23} anchor="middle">un cycle</Label>
          </Appear>
        </Svg>
      </div>
      <div className="grid content-start gap-[16px]">
        <Formula delay={0.7} name="Min" example="Panneau de bambou : environ 236 + 151 = 387">
          demande pendant le délai + stock de sécurité
        </Formula>
        <Formula delay={0.9} name="Max" example="Panneau de bambou : 387 + 401 = 788">
          Min + demande pendant un cycle
        </Formula>
        <Formula delay={1.1} name="Stock de sécurité" example="z vient du taux de service (95 % par défaut), σ est l'écart type de la demande d'un jour, L le nombre de jours à couvrir">
          z × σ × √L
        </Formula>
        <Callout delay={1.5} className="mt-[6px] px-[24px] py-[14px]">
          Les deux premières méthodes partagent ces formules. Ce qui change : la demande attendue.
        </Callout>
      </div>
    </SlideFrame>
  );
}

const Curve = ({ d, color, delay, duration }: { d: string; color: string; delay: number; duration: number }) => (
  <motion.path
    d={d} fill="none" stroke={color} strokeWidth={4} strokeLinejoin="round"
    initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration, ease: "linear", delay }}
  />
);

function Formula({ name, example, delay, children }: { name: string; example: string; delay: number; children: ReactNode }) {
  return (
    <Reveal from="right" delay={delay} className="rounded-[10px] bg-teal-pale px-[24px] py-[14px]">
      <p className="text-[26px] leading-[1.3] font-semibold"><span className="font-bold text-teal">{name} =</span> {children}</p>
      <p className="mt-[4px] text-[21px] leading-[1.35] text-muted">{example}</p>
    </Reveal>
  );
}

export const minMaxLevels: SlideDef = {
  id: "min-max-levels",
  label: "Comment calculer Min et Max",
  module: "mizan",
  Content,
  notes: [
    "Avant de parler de méthodes, que doivent contenir ces deux nombres ?",
    { cue: "Suivre la courbe bleue : le stock baisse, on commande au Min, la livraison arrive" },
    "Quand on atteint le Min, on commande. Il faut alors tenir jusqu'à la livraison : le Min couvre donc la demande pendant le délai, plus un stock de sécurité contre les mauvaises surprises. Le Max y ajoute ce qu'on va consommer jusqu'à la commande suivante.",
    "Pour le panneau de bambou, cela donne un Min de 387 et un Max de 788.",
    "Dans ces formules, la grande inconnue est la demande à venir. Nos deux premières méthodes diffèrent sur ce point : comment l'estimer.",
    { jury: "Les jours à couvrir sont le délai promis par le fournisseur, plus un jour, car la tâche automatique passe une fois par jour : 14 + 1 = 15 pour le bambou." },
  ],
};
