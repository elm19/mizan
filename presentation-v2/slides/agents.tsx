import { Appear } from "@/components/diagram/Appear";
import { Node } from "@/components/diagram/Node";
import { Label, Svg } from "@/components/diagram/Svg";
import { Wire } from "@/components/diagram/Wire";
import { Reveal } from "@/components/motion/Reveal";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

const state = [
  { count: 3, text: "stock, et stock avec les commandes en cours" },
  { count: 6, text: "livraisons attendues, selon leur date" },
  { count: 4, text: "demande sur 7 et 28 jours, variabilité, prévision" },
  { count: 2, text: "délai moyen du fournisseur, et son écart type" },
  { count: 4, text: "jour de la semaine et saison" },
];

const day = [
  { name: "1. Décider", text: "une quantité" },
  { name: "2. Recevoir", text: "ce qui arrive" },
  { name: "3. Servir", text: "la demande" },
  { name: "4. Compter", text: "les trois coûts" },
];

function Content() {
  return (
    <SlideFrame title="Troisième méthode, l'agent : plus de seuils, il décide chaque jour et apprend dans un entrepôt simulé" className="grid grid-cols-[770px_1fr] gap-[60px]">
      <div>
        <Svg width={770} height={392}>
          <Node x={0} y={130} w={210} h={130} title="Agent" subtitle="DQN ou PPO" look="solid" size={32} subSize={25} delay={0.35} />
          <Node x={520} y={130} w={250} h={130} title="Simulateur" subtitle="un jour par étape" look="gold" size={32} subSize={25} delay={0.5} />
          <Wire d="M105 124C130 60 590 60 640 122" delay={0.9} duration={0.7} flow="forward" flowDelay={0.7} />
          <Wire d="M640 266C600 330 150 330 108 268" delay={1.6} duration={0.7} flow="forward" flowDelay={1.3} />
          <Appear delay={1} y={10}>
            <Label x={372} y={22} size={25} anchor="middle"><tspan className="font-bold">Action</tspan> : ne rien commander,</Label>
            <Label x={372} y={54} size={25} anchor="middle">ou l&apos;une de 7 quantités</Label>
          </Appear>
          <Appear delay={1.7} y={-10}>
            <Label x={372} y={352} size={25} anchor="middle"><tspan className="font-bold">État</tspan> : ce qu&apos;il voit le lendemain</Label>
            <Label x={372} y={386} size={25} anchor="middle"><tspan className="font-bold">Récompense</tspan> : l&apos;opposé du coût de la journée</Label>
          </Appear>
        </Svg>
        <FigureTitle title="Une journée dans le simulateur" className="mt-[26px] mb-[10px]" />
        <div className="grid grid-cols-4 gap-[12px]">
          {day.map((d, i) => (
            <Reveal key={d.name} delay={1.9 + i * 0.15} className="rounded-[10px] bg-teal-pale px-[14px] py-[12px] leading-[1.3]">
              <b className="block text-[24px] text-teal">{d.name}</b>
              <span className="text-note">{d.text}</span>
            </Reveal>
          ))}
        </div>
      </div>
      <div>
        <FigureTitle title="L'état : 19 nombres" className="mb-[10px]" />
        <ul className="grid gap-[8px] text-[24px]">
          {state.map((s, i) => (
            <Reveal key={s.text} from="right" delay={0.8 + i * 0.1} className="grid grid-cols-[44px_1fr] items-center gap-[14px] leading-[1.25]">
              <b className="grid h-[38px] place-items-center rounded-[8px] bg-teal text-white">{s.count}</b>
              <span>{s.text}</span>
            </Reveal>
          ))}
        </ul>
        <Reveal delay={1.5} className="mt-[24px] rounded-[12px] border-[3px] border-gold bg-gold-pale px-[24px] py-[16px]">
          <p className="text-[26px] leading-[1.3] font-bold">Récompense = − (h × stock du soir + p × unités manquantes + K si on commande)</p>
        </Reveal>
        <Reveal delay={1.8} className="mt-[16px] text-[24px] leading-[1.35]">
          Une vente manquée est perdue, et une rupture peut coûter cent fois une journée normale. L&apos;agent apprend donc à garder une marge, mais pas trop : le stock aussi se paie.
        </Reveal>
      </div>
    </SlideFrame>
  );
}

export const agents: SlideDef = {
  id: "agents",
  label: "Méthode 3 : l'agent",
  module: "mizan",
  Content,
  notes: [
    "Un Min et un Max restent figés entre deux calculs. La troisième méthode n'a plus de seuils : un agent regarde la situation chaque jour, et décide d'une quantité. Il apprend par essais et erreurs, dans un entrepôt simulé.",
    { cue: "Suivre la boucle" },
    "Chaque jour, il choisit : ne rien commander, ou l'une de sept quantités. Le simulateur reçoit les livraisons, sert la demande, et compte les coûts.",
    { cue: "Montrer les 19 nombres" },
    "Pour décider, il voit 19 nombres. Un Min-Max ne regarde que le stock ; lui voit aussi la demande récente, les livraisons attendues et l'irrégularité du fournisseur.",
    { cue: "Montrer la récompense" },
    "Sa récompense est l'opposé du coût de la journée, avec les trois mêmes coûts que tout à l'heure : stocker, manquer, commander. Moins ça coûte, mieux il est noté. C'est exactement ce que nous mesurons ensuite dans l'évaluation.",
    { jury: "Les sept quantités vont de 0,25 à 2 fois la quantité économique, √(2KD/h), avec le minimum du fournisseur. La récompense est multipliée par une constante propre au produit : elle ne change pas la meilleure politique, mais stabilise l'apprentissage. L'agent voit la date attendue d'une livraison, jamais la vraie." },
  ],
};
