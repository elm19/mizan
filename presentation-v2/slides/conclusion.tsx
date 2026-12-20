import { Reveal } from "@/components/motion/Reveal";
import { WordReveal } from "@/components/motion/WordReveal";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

const modules = [
  {
    name: "Mizan",
    points: [
      ["Acquis", "les vrais coûts et délais font passer la méthode simple de 598,65 à 31,39 par jour"],
      ["Limite", "données générées, une seule histoire de demande"],
      ["Suite", "essai en entreprise en mode suggestion, puis décisions sur plusieurs produits à la fois"],
    ],
  },
  {
    name: "Mizan Copilot",
    points: [
      ["Acquis", "les vues et les exemples font passer le même modèle de 2 à 29 bonnes réponses sur 57"],
      ["Limite", "en local, 34 à 47 % de réponses justes sur 174 questions de test, 40 à 50 s par question"],
      ["Limite", "pas encore d'essai avec de vrais acheteurs"],
      ["Suite", "un modèle local plus fort et un catalogue enrichi par les corrections des utilisateurs"],
    ],
  },
];

function Content() {
  return (
    <SlideFrame onDark title="Ce que nous retenons des deux modules" className="grid grid-rows-[auto_1fr_auto] gap-[44px] text-white">
      <p className="wide max-w-[1300px] text-[58px] leading-[1.14] font-bold text-balance text-gold-light">
        <WordReveal text="Dans les deux modules, des données bien préparées ont plus compté que la puissance de l'algorithme." delay={0.5} step={0.05} />
      </p>
      <div className="grid grid-cols-2 gap-[80px]">
        {modules.map((m, i) => (
          <Reveal key={m.name} delay={1.4 + i * 0.25}>
            <h3 className="mb-[10px] border-b-2 border-white/30 pb-[10px] text-lead font-bold">{m.name}</h3>
            <dl className="grid gap-[12px] text-[26px] leading-[1.34]">
              {m.points.map(([term, text]) => (
                <div key={text} className="grid grid-cols-[100px_1fr]">
                  <dt className="font-bold text-gold-light">{term}</dt>
                  <dd>{text}</dd>
                </div>
              ))}
            </dl>
          </Reveal>
        ))}
      </div>
      <Reveal delay={2} className="text-[30px] font-bold">Merci de votre attention. Nous sommes prêts à répondre à vos questions.</Reveal>
    </SlideFrame>
  );
}

export const conclusion: SlideDef = {
  id: "conclusion",
  label: "Conclusion",
  backdrop: "full",
  Content,
  notes: [
    "Pour conclure, nous avons construit deux modules qui se complètent. Mizan prépare la décision, de la vente enregistrée jusqu'à la commande. Mizan Copilot donne les faits pour juger cette décision.",
    "Nous les avons évalués séparément, et ils nous ont appris la même chose : des données bien préparées ont plus compté que la puissance de l'algorithme.",
    { cue: "Montrer les deux colonnes" },
    "Pour Mizan, ce sont les vrais coûts et les vrais délais. Pour le copilote, ce sont les six vues et les exemples.",
    "Les deux ont aussi leurs limites. Les données sont générées. En local, le copilote ne répond juste qu'à 34 à 47 % des questions de test, donc ses réponses se vérifient. Et aucun des deux n'a été essayé par de vrais acheteurs. C'est la prochaine étape : un essai en entreprise, où Mizan suggère et où une personne décide.",
    "Je vous remercie de votre attention, et nous sommes prêts à répondre à vos questions.",
  ],
};
