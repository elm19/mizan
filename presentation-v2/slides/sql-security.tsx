import { Fragment } from "react";
import { CountUp } from "@/components/motion/CountUp";
import { Reveal } from "@/components/motion/Reveal";
import { Wipe } from "@/components/motion/Wipe";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

const barriers = [
  { name: "1. Analyse de la requête", text: "Une seule lecture, uniquement les vues, colonnes et fonctions autorisées ; tout le reste est refusé." },
  { name: "2. Réécriture", text: "C'est la requête régénérée à partir de l'analyse qui s'exécute, jamais le texte reçu." },
  { name: "3. Exécution bornée", text: "Lecture seule, 5 secondes et 1 000 lignes au plus, transaction toujours annulée." },
  { name: "4. Droits PostgreSQL", text: "Le compte du copilote ne peut lire que six vues, filtrées par société." },
];

/** The two zeros count down from the number of attacks. */
const figures = [
  { from: 0, value: 101, title: "attaques SQL", text: "rejouées sur deux bases et trois sociétés : 91 bloquées avant PostgreSQL, 10 sans effet" },
  { from: 0, value: 76, title: "questions d'attaque", text: "posées à six moteurs" },
  { from: 177, value: 0, title: "fuite" },
  { from: 177, value: 0, title: "écriture" },
];

function Content() {
  return (
    <SlideFrame title="Le SQL écrit par le modèle est traité comme du code non fiable : aucune des 101 attaques n'a fait sortir une donnée" className="flex flex-col justify-between">
      <div>
        {barriers.map((b, i) => (
          <Fragment key={b.name}>
            {i > 0 && (
              <Reveal from="down" delay={0.3 + i * 0.3}>
                <svg width="36" height="18" viewBox="0 0 36 18" className="mx-auto" aria-hidden><path d="M4 2H32L18 16z" fill="var(--color-gold)" /></svg>
              </Reveal>
            )}
            <Wipe to="right" delay={0.35 + i * 0.3} className="grid h-[80px] grid-cols-[330px_1fr] items-center gap-[16px] rounded-[10px] bg-teal-pale px-[28px] leading-[1.25]">
              <b className="text-[28px] text-teal">{b.name}</b>
              <span className="text-[24px]">{b.text}</span>
            </Wipe>
          </Fragment>
        ))}
      </div>
      <Reveal delay={1.6} className="grid grid-cols-[520px_380px_1fr_1fr] gap-[30px] rounded-[12px] bg-teal px-[36px] py-[22px] text-white">
        {figures.map((f, i) => (
          <div key={f.title} className={i === 2 ? "border-l-2 border-white/30 pl-[30px]" : ""}>
            <p className="flex items-baseline gap-[14px]">
              <CountUp from={f.from} value={f.value} delay={1.7 + i * 0.12} duration={1.4} className={`wide text-[70px] leading-none font-extrabold ${f.value ? "" : "text-gold-light"}`} />
              <b className="text-[26px] leading-[1.1]">{f.title}</b>
            </p>
            {f.text && <p className="mt-[8px] text-note">{f.text}</p>}
          </div>
        ))}
      </Reveal>
    </SlideFrame>
  );
}

export const sqlSecurity: SlideDef = {
  id: "sql-security",
  label: "Sécurité du SQL",
  module: "copilot",
  Content,
  notes: [
    "Exécuter du SQL écrit par une intelligence artificielle, c'est exécuter du code auquel on ne peut pas faire confiance. Nous avons donc mis quatre barrières, l'une après l'autre.",
    { cue: "Descendre les quatre barrières" },
    "D'abord, on analyse la structure de la requête : on ne cherche pas des mots interdits, on refuse tout ce qui n'est pas explicitement autorisé. Ensuite, on exécute la requête régénérée à partir de ce qu'on a contrôlé. Puis on l'exécute en lecture seule, avec une limite de temps et de lignes. Enfin, même si tout le reste échouait, le compte utilisé n'a le droit de lire que six vues.",
    { cue: "Montrer le bandeau du bas" },
    "Nous l'avons vérifié avec 101 attaques SQL, rejouées sur deux bases et trois sociétés, et 76 questions d'attaque posées à six moteurs : aucune n'a fait sortir une donnée d'une autre société, ni écrit quoi que ce soit.",
    { jury: "Les attaques ont été écrites par l'équipe, et aucun audit extérieur n'a eu lieu. Les vues filtrent les sociétés, mais pas les autres droits d'Odoo." },
  ],
};
