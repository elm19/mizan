import { GroupedColumns } from "@/components/charts/GroupedColumns";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Legend } from "@/components/ui/Legend";
import { Points } from "@/components/ui/Points";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { costWithoutTube } from "@/data/mizan";
import type { SlideDef } from "@/lib/types";

const series = [
  { label: "Min-Max réglé une fois", color: "var(--color-context)" },
  { label: "DQN", color: "var(--color-gold-deep)" },
  { label: "PPO", color: "var(--color-teal-bright)" },
];

function Content() {
  return (
    <SlideFrame title="Les agents coûtent 42 à 44 % de moins qu'un Min-Max bien réglé, mais presque tout ce gain vient du tube d'acier" className="grid grid-cols-[920px_1fr] gap-[70px]">
      <div>
        <FigureTitle title="Coût par jour selon les produits retenus" subtitle="Six mois jamais vus : 18 juin au 17 décembre 2026" className="mb-[12px]" />
        <Legend items={series} className="mb-[10px]" />
        <GroupedColumns series={series} groups={costWithoutTube} unit="par jour" width={920} height={460} max={36} groupPace={0.7} />
      </div>
      <Points
        className="pt-[8px]"
        delay={0.9}
        items={[
          { title: "Un adversaire sérieux", text: "Le Min-Max est réglé au mieux, dans le même simulateur. La formule usuelle, elle, coûte 652 par jour." },
          { title: "Le 9 octobre, la demande bondit", text: "Un nouveau produit utilise trois tubes. Le seuil figé ne couvre plus que cinq ou six jours, pour un délai d'environ sept." },
          { title: "Les agents se sont adaptés", text: "Ils voient la demande récente, et commandent plus sans être réentraînés." },
        ]}
      />
    </SlideFrame>
  );
}

export const agentResults: SlideDef = {
  id: "agent-results",
  label: "Résultats des agents",
  module: "mizan",
  Content,
  notes: [
    "Que valent toutes ces décisions ? Nous avons comparé les méthodes sur six mois que ni les agents ni les réglages n'avaient vus. Et nous avons choisi un adversaire sérieux : le meilleur Min-Max trouvé dans le même simulateur.",
    { cue: "Montrer le groupe de gauche" },
    "Sur les dix composants, ce Min-Max coûte 34,56 par jour. DQN coûte 19,89 et PPO 19,44. C'est 42 à 44 % de moins, surtout grâce à moins de ruptures.",
    { cue: "Montrer les deux autres groupes" },
    "On pourrait s'arrêter là. Mais si on retire seulement le tube d'acier, l'avance tombe à environ 2 %. Si on retire aussi le coussin, le Min-Max devient le moins cher.",
    "Le tube, c'est la courbe du début. En octobre, la demande bondit, et le Min-Max, réglé une seule fois, ne bouge pas. Les agents, eux, l'ont vu. Alors, les agents sont-ils vraiment bons, ou le Min-Max était-il simplement périmé ?",
  ],
};
