import { Reveal } from "@/components/motion/Reveal";
import { Wipe } from "@/components/motion/Wipe";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

const methods = [
  { name: "Manuelle", text: "L'acheteur saisit les seuils, comme dans Odoo.", output: "Min et Max fixes", height: 280 },
  { name: "Historique des ventes", text: "La demande future est la moyenne des ventes passées.", output: "Min et Max recalculés", height: 350 },
  { name: "Prévision de la demande", text: "Un modèle entraîné anticipe la tendance et les saisons.", output: "Min et Max recalculés", height: 420 },
  { name: "Apprentissage par renforcement", text: "Un agent observe chaque jour le stock, les livraisons attendues, la demande récente et les délais.", output: "Une quantité par jour", height: 490, agent: true },
];

function Content() {
  return (
    <SlideFrame title="Odoo laisse l'acheteur saisir deux seuils : Mizan propose trois méthodes pour ne plus les deviner" className="flex flex-col justify-end gap-[26px]">
      <div className="grid grid-cols-4 items-end gap-[18px]">
        {methods.map((m, i) => (
          <Wipe key={m.name} delay={0.35 + i * 0.22} style={{ height: m.height }} className={`rounded-[10px] ${m.agent ? "bg-teal text-white" : "bg-teal-pale"}`}>
            <Reveal delay={0.6 + i * 0.22} className="flex h-full flex-col gap-[10px] p-[26px]">
              <h3 className={`text-[31px] leading-[1.15] font-bold ${m.agent ? "" : "text-teal"}`}>{m.name}</h3>
              <p>{m.text}</p>
              <p className="mt-auto font-semibold">{m.output}</p>
            </Reveal>
          </Wipe>
        ))}
      </div>
      <Reveal delay={1.5} className="text-note text-muted">
        L&apos;application estime le coût de chaque méthode et recommande la plus simple qui suffit.
      </Reveal>
    </SlideFrame>
  );
}

export const fourMethods: SlideDef = {
  id: "four-methods",
  label: "Quatre méthodes",
  module: "mizan",
  Content,
  notes: [
    "Odoo nous demande un minimum et un maximum, sans dire lesquels. Mizan propose donc trois méthodes pour ne plus les deviner. L'acheteur choisit, produit par produit.",
    { cue: "Suivre les marches, de gauche à droite" },
    "À gauche, la saisie manuelle, comme dans Odoo. Ensuite, nos trois méthodes. La première utilise la moyenne des ventes passées. La deuxième utilise un modèle de prévision, qui anticipe la tendance et les saisons. La troisième confie le produit à un agent, qui décide chaque jour d'une quantité.",
    "Pour aider à choisir, Mizan estime ce que chaque méthode coûterait, puis il recommande la plus simple, tant qu'elle ne coûte pas nettement plus cher que la meilleure. C'est un choix volontaire : une méthode complexe doit mériter sa place.",
    "Commençons par les deux méthodes qui calculent un Min et un Max. Nous verrons les agents ensuite.",
  ],
};
