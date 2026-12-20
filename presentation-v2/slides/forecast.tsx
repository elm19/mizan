import { Appear } from "@/components/diagram/Appear";
import { Node } from "@/components/diagram/Node";
import { Label, Svg } from "@/components/diagram/Svg";
import { Wire } from "@/components/diagram/Wire";
import { Reveal } from "@/components/motion/Reveal";
import { Points } from "@/components/ui/Points";
import { Screenshot } from "@/components/ui/Screenshot";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

function Content() {
  return (
    <SlideFrame title="Deuxième méthode, la prévision : un modèle anticipe la demande, testé sur des ventes qu'il n'a pas vues" className="grid grid-cols-[930px_1fr] gap-[60px]">
      <div>
        <Screenshot
          src="/images/previsions.png" alt="Écran Forecast : ventes, période testée et prévision de la chaise ergonomique"
          natural={[2880, 1800]} width={930} height={400} imageWidth={930} top={-112}
          focus={{ x: 624, y: 180, w: 144, h: 186 }}
        />
        <Reveal delay={0.7} className="mt-[12px] text-note text-muted">
          Chaise ergonomique : 96 % de précision, 88 % d&apos;erreur en moins que la moyenne
        </Reveal>
        <Svg width={930} height={136} className="mt-[16px]">
          <Node x={0} y={4} w={250} h={52} title="Chaise ergonomique" size={23} delay={0.9} />
          <Node x={0} y={76} w={250} h={52} title="Bras double écran" size={23} delay={1} />
          <Wire d="M256 30H420V67H520" delay={1.2} duration={0.7} flow="forward" />
          <Wire d="M256 102H420V67H520" delay={1.2} duration={0.7} flow="forward" flowDelay={0.6} />
          <Appear delay={1.4} y={0}>
            <Label x={290} y={22} size={24} bold>4 tubes</Label>
            <Label x={290} y={130} size={24} bold>3 tubes</Label>
          </Appear>
          <Appear delay={1.9}>
            <Label x={536} y={62} size={26} bold>1 677 tubes en novembre 2026</Label>
            <Label x={536} y={94} size={23} tone="muted">alors qu&apos;aucun n&apos;est vendu seul</Label>
          </Appear>
        </Svg>
      </div>
      <Points
        className="gap-[18px]!"
        items={[
          { title: "Remonter les nomenclatures", text: "La demande d'un composant vient des produits qui le contiennent." },
          { title: "Six algorithmes", text: "Trois statistiques, trois par renforcement. Aucun n'est le meilleur partout." },
          { title: "Un verdict affiché", text: "Précision, gain face à la moyenne, biais. Un modèle faible est signalé comme tel." },
          { title: "Puis Min et Max", text: "Mêmes formules, avec la demande prévue : les seuils montent avant la haute saison." },
        ]}
      />
    </SlideFrame>
  );
}

export const forecast: SlideDef = {
  id: "forecast",
  label: "Méthode 2 : la prévision",
  module: "mizan",
  Content,
  notes: [
    "La deuxième méthode ne regarde plus seulement la moyenne : elle prévoit. Il faut d'abord connaître la demande. Un tube d'acier n'est jamais vendu seul. Mizan remonte donc les nomenclatures : une chaise contient quatre tubes, un bras double écran en contient trois. On obtient ainsi 1 677 tubes pour novembre 2026.",
    "Ensuite, on prévoit. Six algorithmes sont disponibles. Pour les évaluer, on cache au modèle les 20 % de ventes les plus récentes, et on lui demande de les prédire.",
    { cue: "Montrer la zone « Tested » sur la capture" },
    "Pour la chaise, la précision est de 96 %, avec 88 % d'erreur en moins que la simple moyenne.",
    "Mais ce n'est pas toujours aussi bon. Pour le bureau de direction, qui se vend rarement, la précision tombe à 15 %, et Mizan affiche lui-même que le modèle est faible.",
    "Cette demande prévue entre ensuite dans les mêmes formules. Le Min et le Max montent donc avant la haute saison, et non après.",
  ],
};
