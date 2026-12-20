import { RateColumns } from "@/components/charts/RateColumns";
import { Callout } from "@/components/ui/Callout";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { unanimousAccuracy } from "@/data/copilot";
import type { SlideDef } from "@/lib/types";

function Content() {
  return (
    <SlideFrame title="Même quand les cinq essais sont d'accord, la réponse peut être fausse : la requête reste affichée" className="flex flex-col justify-between">
      <div>
        <FigureTitle title="Part de réponses justes quand les cinq essais concordent" subtitle="142 questions de test qui ont une réponse. Trait : intervalle à 95 %" className="mb-[6px]" />
        <RateColumns
          rows={unanimousAccuracy} detail={(r) => `sur ${r.total} réponses unanimes`}
          width={1440} height={448} max={100} barWidth={190} valuesInside reference={{ at: 100, label: "100 % : toujours juste" }} delay={0.5}
        />
      </div>
      <Callout delay={1.5} className="px-[28px] py-[14px] text-center text-[30px]">
        La confiance indique quand se méfier, pas quand croire.
      </Callout>
    </SlideFrame>
  );
}

export const unanimousAttempts: SlideDef = {
  id: "unanimous-attempts",
  label: "Ce que vaut l'accord des essais",
  module: "copilot",
  Content,
  notes: [
    "L'accord des cinq essais filtre beaucoup d'erreurs, mais ce n'est pas une preuve.",
    { cue: "Montrer la barre de droite, puis les trois autres" },
    "Sur notre test, quand les cinq essais concordent, la réponse est juste 83 % du temps avec le modèle externe, et seulement 51 à 61 % avec le modèle local. Plusieurs essais d'un petit modèle peuvent s'accorder sur la même erreur.",
    "C'est pour cela que la requête est toujours affichée, et que l'acheteur peut la corriger, comme on le verra dans un instant.",
    { jury: "83 % n'est pas la précision du copilote : c'est celle du seul modèle externe, et seulement quand les cinq essais concordent." },
  ],
};
