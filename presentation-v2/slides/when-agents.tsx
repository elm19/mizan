import { GroupedColumns } from "@/components/charts/GroupedColumns";
import { Reveal } from "@/components/motion/Reveal";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Legend } from "@/components/ui/Legend";
import { Points } from "@/components/ui/Points";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { simpleOrAgent } from "@/data/mizan";
import type { SlideDef } from "@/lib/types";

const series = [
  { label: "Prévision, coûts et délais réels", color: "var(--color-context)" },
  { label: "DQN", color: "var(--color-gold-deep)" },
  { label: "PPO", color: "var(--color-teal-bright)" },
];

function Content() {
  return (
    <SlideFrame title="Un agent mérite sa place quand les livraisons sont irrégulières ou que la demande change d'un coup" className="grid grid-cols-[870px_1fr] gap-[70px]">
      <div>
        <FigureTitle title="Coût par jour : la meilleure méthode simple face aux agents" subtitle="Irrégulières : écarts de délai doublés, et une commande sur dix très en retard" className="mb-[12px]" />
        <Legend items={series} className="mb-[10px]" />
        <GroupedColumns series={series} groups={simpleOrAgent} unit="par jour" width={870} height={390} max={58} groupPace={0.7} />
        <Reveal delay={2.4} className="mt-[16px]">
          <b className="text-teal">Pour nos dix composants :</b> l&apos;historique pour 5, la prévision pour 3, un agent pour 2.
        </Reveal>
      </div>
      <Points
        className="gap-[18px]! text-[24px]"
        delay={0.9}
        items={[
          { title: "Livraisons irrégulières", text: "DQN coûte 25,64, contre 41,65 pour la meilleure méthode simple." },
          { title: "Demande qui bondit", text: "L'agent voit les ventes des 7 et 28 derniers jours, et s'adapte sans être réentraîné." },
          { title: "Sinon, rester simple", text: "Si la demande est stable, un Min-Max bien calculé suffit, et il s'explique mieux." },
          { title: "À surveiller", text: "PPO devient instable quand les délais varient trop." },
        ]}
      />
    </SlideFrame>
  );
}

export const whenAgents: SlideDef = {
  id: "when-agents",
  label: "Quand choisir un agent",
  module: "mizan",
  Content,
  notes: [
    "Alors, quand faut-il un agent ?",
    { cue: "Montrer les groupes, de gauche à droite" },
    "Sans les vis, la prévision avec les vrais coûts est la moins chère. Sur les dix composants, les agents passent devant. Et quand les livraisons deviennent très irrégulières, DQN est nettement le meilleur, alors que PPO, lui, devient instable.",
    "Un agent est donc utile quand la situation change vite : des livraisons imprévisibles, ou une demande qui bondit, comme pour le tube. Quand tout est stable, une méthode simple suffit, et elle est plus facile à expliquer.",
    "C'est ce que recommande Mizan pour nos dix composants : l'historique pour cinq, la prévision pour trois, et un agent pour deux, la serrure et les vis.",
    "Voilà pour la décision. Marc va maintenant vous présenter le second module.",
  ],
};
