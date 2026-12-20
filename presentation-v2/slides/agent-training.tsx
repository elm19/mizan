import { LineChart } from "@/components/charts/LineChart";
import { Label, Svg } from "@/components/diagram/Svg";
import { Wipe } from "@/components/motion/Wipe";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Legend } from "@/components/ui/Legend";
import { Points } from "@/components/ui/Points";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { learningCurves } from "@/data/mizan";
import type { SlideDef } from "@/lib/types";
import { formatNumber } from "@/lib/typography";

const algorithms = [
  { name: "PPO", color: "var(--color-teal-bright)", points: learningCurves.ppo },
  { name: "DQN", color: "var(--color-gold-deep)", points: learningCurves.dqn },
];

function Content() {
  return (
    <SlideFrame title="L'agent s'entraîne sur deux ans de ventes rejouées, et les six derniers mois lui restent cachés" className="grid grid-cols-[770px_1fr] gap-[66px]">
      <div>
        <FigureTitle title="Trois périodes séparées" className="mb-[8px]" />
        <Wipe to="right" delay={0.5}>
          <Svg width={770} height={104}>
            <rect width={498} height={62} rx={6} fill="var(--color-teal)" />
            <rect x={502} width={132} height={62} rx={6} fill="var(--color-teal-mid)" />
            <rect x={638} width={132} height={62} rx={6} fill="var(--color-gold)" />
            <Label x={249} y={40} size={25} anchor="middle" tone="white" bold>Entraînement</Label>
            <Label x={568} y={40} size={23} anchor="middle" bold>Validation</Label>
            <Label x={704} y={40} size={23} anchor="middle" bold>Test</Label>
            <Label x={0} y={94} tone="muted">janvier 2024</Label>
            <Label x={502} y={94} tone="muted" anchor="middle">déc. 2025</Label>
            <Label x={636} y={94} tone="muted" anchor="middle">juin</Label>
            <Label x={770} y={94} tone="muted" anchor="end">déc. 2026</Label>
          </Svg>
        </Wipe>
        <Points
          className="mt-[24px] gap-[16px]!"
          delay={0.9}
          items={[
            { title: "Des épisodes toujours différents", text: "180 jours, avec une date et un stock de départ au hasard. La demande est mélangée à quatre semaines près, et les délais viennent de vraies réceptions." },
            { title: "Deux algorithmes", text: "DQN estime ce que vaut chaque quantité, puis prend la meilleure. PPO ajuste directement sa façon de choisir." },
            { title: "La meilleure version est gardée", text: "L'agent est mesuré quinze fois pendant l'entraînement, qui dure de 27 à 76 secondes, sans carte graphique." },
          ]}
        />
      </div>
      <div>
        <FigureTitle title="Apprentissage sur le tube d'acier" subtitle="Coût par jour en validation, échelle logarithmique" className="mb-[12px]" />
        <Legend items={algorithms.map((a) => ({ label: a.name, color: a.color }))} className="mb-[10px]" />
        <LineChart
          width={604} height={450} log xDomain={[0, 205]} yDomain={[1, 200]} xLabel="Jours simulés" delay={0.8} duration={2.2}
          yTicks={[1, 10, 100].map((at) => ({ at, label: String(at) }))}
          xTicks={[0, 50, 100, 150, 200].map((at) => ({ at, label: formatNumber(at * 1000) }))}
          series={algorithms.map((a) => ({
            ...a,
            tips: a.points.map(([days, cost]) => `${a.name}, ${formatNumber(days * 1000)} jours : ${formatNumber(cost, 2)} par jour`),
          }))}
        />
      </div>
    </SlideFrame>
  );
}

export const agentTraining: SlideDef = {
  id: "agent-training",
  label: "L'entraînement des agents",
  module: "mizan",
  Content,
  notes: [
    { cue: "Montrer les trois périodes" },
    "L'agent apprend sur deux ans de ventes. Les six derniers mois sont exclus : le programme d'entraînement ne les reçoit même pas.",
    "Si on lui rejouait toujours la même histoire, il l'apprendrait par cœur. Chaque épisode est donc différent : une autre date, un autre stock de départ, des ventes mélangées et des délais tirés parmi de vraies réceptions.",
    "Nous avons entraîné deux algorithmes connus, DQN et PPO.",
    { cue: "Montrer la courbe" },
    "Au début, l'agent commande presque au hasard et coûte très cher. Puis le coût chute et se stabilise autour de 2 par jour. Un entraînement dure entre 27 et 76 secondes, sur un simple processeur.",
    { jury: "Même réseau pour les deux : 2 couches de 64 neurones, actualisation 0,99. DQN joue 120 000 jours simulés, PPO 200 000. La version gardée est choisie dans le simulateur, pas sur la validation." },
  ],
};
