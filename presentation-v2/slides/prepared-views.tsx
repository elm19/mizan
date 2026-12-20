import { RateColumns } from "@/components/charts/RateColumns";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Points } from "@/components/ui/Points";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { viewsEffect } from "@/data/copilot";
import type { SlideDef } from "@/lib/types";

function Content() {
  return (
    <SlideFrame title="Sans les vues préparées, le modèle ne trouve presque rien" className="grid grid-cols-[850px_1fr] gap-[80px]">
      <div>
        <FigureTitle title="Réponses justes selon ce que reçoit le modèle" subtitle="Mêmes 57 questions de test, même modèle local. Trait : intervalle à 95 %" />
        <RateColumns rows={viewsEffect} detail={(r) => `${r.right} sur ${r.total}`} width={850} height={570} max={66} barWidth={170} pace={0.6} delay={0.5} />
      </div>
      <Points
        className="gap-[40px]! pt-[8px]"
        delay={0.9}
        items={[
          { title: "Les vues parlent la langue de l'acheteur", text: "Noms en français, colonnes commentées, jointures d'Odoo déjà faites." },
          { title: "Elles isolent les sociétés", text: "Les tables d'Odoo ne le font pas." },
          { title: "Un écart net", text: "p = 0,002, alors que les tables avaient été réduites aux seules colonnes utiles." },
        ]}
      />
    </SlideFrame>
  );
}

export const preparedViews: SlideDef = {
  id: "prepared-views",
  label: "Pourquoi des vues",
  module: "copilot",
  Content,
  notes: [
    "Pourquoi passer par des vues, plutôt que de donner au modèle les tables d'Odoo ? Nous l'avons mesuré.",
    { cue: "Montrer les barres, de gauche à droite" },
    "Sur les mêmes 57 questions, avec le même modèle local, les tables d'Odoo ne donnent que 2 bonnes réponses. Les vues seules en donnent 12, et les vues avec des exemples 29, soit la moitié.",
    "Les vues traduisent Odoo dans la langue de l'acheteur, et elles isolent les sociétés. C'est donc à la fois une question d'exactitude et de sécurité.",
  ],
};
