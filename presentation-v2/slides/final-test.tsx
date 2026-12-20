import { RateBars } from "@/components/charts/RateBars";
import { Reveal } from "@/components/motion/Reveal";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Legend } from "@/components/ui/Legend";
import { Points } from "@/components/ui/Points";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { engineLegend, finalTest } from "@/data/copilot";
import type { SlideDef } from "@/lib/types";

function Content() {
  return (
    <SlideFrame title="Sur 174 questions jamais vues, le modèle local égale des règles écrites à la main ; le modèle externe fait mieux" className="grid grid-cols-[930px_1fr] gap-[60px]">
      <div>
        <FigureTitle title="Réponses justes sur 174 questions" subtitle="Trait : intervalle à 95 %" className="mb-[10px]" />
        <Legend items={engineLegend} className="mb-[8px]" />
        <RateBars rows={finalTest} width={930} labelWidth={300} max={75} ticks={[0, 25, 50, 75]} rowHeight={74} barHeight={50} delay={0.5} />
        <Reveal delay={1.7} className="mt-[12px] text-[20px] leading-[1.3] text-muted">
          Mesuré du 21 novembre au 17 décembre 2026 sur la version évaluée et sa base de démonstration.
        </Reveal>
      </div>
      <Points
        className="gap-[16px]! text-[24px]"
        delay={0.9}
        items={[
          { title: "Un test passé une seule fois", text: "Protocole fixé avant d'ouvrir les 174 questions, dont 60 écrites par des personnes extérieures au projet." },
          { title: "Le local égale les règles", text: "47 % contre 43 %, un écart non significatif. Le catalogue, choisi pour sa sûreté, fait 34 %." },
          { title: "L'externe fait mieux", text: "60 %, mais la question sort de l'entreprise." },
          { title: "Il sait se taire", text: "Sur les 32 questions sans réponse dans la base, il s'abstient de 21 à 27 fois selon le moteur." },
        ]}
      />
    </SlideFrame>
  );
}

export const finalTestSlide: SlideDef = {
  id: "final-test",
  label: "Le test sur 174 questions",
  module: "copilot",
  Content,
  notes: [
    "Que vaut le copilote ? Nous avons réuni 262 questions, écrites par l'équipe, par des personnes extérieures au projet et par des modèles de langue, et nous en avons mis 174 de côté. Le protocole a été fixé avant de les ouvrir, et chaque moteur n'a été testé qu'une fois.",
    { cue: "Montrer les barres, de haut en bas" },
    "La première barre est une référence sans intelligence artificielle : des règles écrites à la main, qui répondent juste à 43 %. Notre meilleur moteur local, qui écrit le SQL lui-même, fait 47 % : c'est mieux, mais l'écart n'est pas significatif. Le catalogue de fonctions, choisi parce qu'il n'écrit jamais de SQL, fait moins bien : 34 %.",
    "Le modèle externe, beaucoup plus gros, atteint 60 %, et surtout 21 des 33 questions les plus difficiles, contre 6 en local. Mais la question sort alors de l'entreprise.",
    "Enfin, sur les 32 questions sans réponse dans la base, le copilote s'abstient de 21 à 27 fois selon le moteur.",
    { jury: "Le modèle local est Qwen2.5-Coder 7B, exécuté sur le poste ; le modèle externe est gpt-oss-120b, servi par Groq. En local, une question demande 40 à 50 secondes en médiane, parce que le modèle est interrogé cinq fois." },
  ],
};
