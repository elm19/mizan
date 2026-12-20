import { GainBars } from "@/components/charts/GainBars";
import { Reveal } from "@/components/motion/Reveal";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Legend } from "@/components/ui/Legend";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { forecastGain, gainLegend } from "@/data/mizan";
import type { SlideDef } from "@/lib/types";

const methods = [
  {
    name: "Choisir l'historique",
    lines: [
      ["Quand", "demande stable, historique court, ou ventes que le modèle prévoit mal"],
      ["Pour", "immédiat, et facile à vérifier"],
      ["Contre", "Min et Max suivent une hausse avec retard"],
    ],
  },
  {
    name: "Choisir la prévision",
    lines: [
      ["Quand", "croissance ou saisons régulières, avec assez d'historique"],
      ["Pour", "Min et Max montent avant la haute saison"],
      ["Contre", "un modèle à entraîner, et à écarter s'il est faible"],
    ],
  },
];

function Content() {
  return (
    <SlideFrame title="La prévision vaut l'effort quand la demande évolue ; quand elle est stable, la moyenne suffit" className="grid grid-cols-[720px_1fr] gap-[70px]">
      <div>
        <FigureTitle title="Erreur évitée par la prévision, face à la moyenne" subtitle="Mesurée sur des ventes cachées au modèle" className="mb-[14px]" />
        <Legend items={gainLegend} className="mb-[16px] gap-[22px]!" />
        <GainBars rows={forecastGain} width={720} zero={404} scale={2.3} labelWidth={236} rowHeight={62} barHeight={40} delay={0.5} />
        <Reveal delay={1.4} className="mt-[18px] text-note text-muted">Mizan affiche ce gain pour chaque produit, et signale un modèle faible.</Reveal>
      </div>
      <div className="grid content-start gap-[22px]">
        {methods.map((m, i) => (
          <Reveal key={m.name} from="right" delay={0.8 + i * 0.3} className="rounded-[12px] bg-teal-pale px-[28px] py-[20px]">
            <h3 className="mb-[10px] text-lead font-bold text-teal">{m.name}</h3>
            <dl className="grid gap-[8px] text-[24px] leading-[1.32]">
              {m.lines.map(([term, text]) => (
                <div key={term} className="grid grid-cols-[100px_1fr]">
                  <dt className="font-bold">{term}</dt>
                  <dd>{text}</dd>
                </div>
              ))}
            </dl>
          </Reveal>
        ))}
      </div>
    </SlideFrame>
  );
}

export const historyOrForecast: SlideDef = {
  id: "history-or-forecast",
  label: "Historique ou prévision ?",
  module: "mizan",
  Content,
  notes: [
    "Alors, laquelle choisir ? Nous comparons toujours le modèle à la simple moyenne, sur des ventes qu'il n'a pas vues.",
    { cue: "Montrer les barres du haut" },
    "Pour l'armoire, la chaise ou la table de jardin, la demande monte ou suit des saisons : la prévision évite plus de 80 % de l'erreur.",
    { cue: "Montrer le croissant, puis le bureau" },
    "Le croissant est prévu avec 94,5 % de précision, ce qui semble excellent. Mais sa demande est si stable que la moyenne fait presque aussi bien : le gain n'est que de 4 %. Et pour le bureau de direction, qui se vend rarement, le modèle fait pire que la moyenne.",
    "La règle est donc simple : la prévision quand la demande évolue, l'historique quand elle est stable.",
  ],
};
