import { Appear } from "@/components/diagram/Appear";
import { Node } from "@/components/diagram/Node";
import { Label, Svg } from "@/components/diagram/Svg";
import { Wire } from "@/components/diagram/Wire";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

function Content() {
  return (
    <SlideFrame title="Notre réponse : deux modules dans Odoo, l'un prépare la décision, l'autre donne accès aux faits">
      <Svg width={1440} height={614}>
        <Node x={200} y={0} w={1040} h={58} title="Acheteur" look="dark" size={28} delay={0.3} />

        <Appear delay={0.4}>
          <rect x={60} y={134} width={1320} height={248} rx={16} fill="#f4f8f8" stroke="#b9c8cb" strokeWidth={2} />
          <Label x={720} y={172} size={28} anchor="middle" bold>Odoo 20</Label>
        </Appear>
        <ModuleBox x={90} name="Mizan" delay={0.6} lines={["Prévoit la demande, règle les seuils,", "entraîne des agents, crée", "les commandes d'achat."]} />
        <ModuleBox x={830} name="Mizan Copilot" gold delay={0.75} lines={["Répond en français, montre", "sa requête, explique les modèles", "entraînés par Mizan."]} />

        <Wire d="M350 64V158" ends="both" delay={0.9} flow="both" />
        <Note x={368} y={108} delay={1}>choisit, valide</Note>
        <Wire d="M1090 64V158" ends="both" delay={1} flow="both" flowDelay={0.4} />
        <Note x={1108} y={108} delay={1.1}>questionne</Note>

        <Node x={0} y={474} w={290} h={98} title="Entraînements" subtitle="processus séparé" size={25} delay={1.1} />
        <Node x={400} y={474} w={290} h={98} title="Base de l'ERP" subtitle="PostgreSQL 17" look="outline" size={25} delay={1.2} />
        <Node x={820} y={474} w={290} h={98} title="Service du copilote" subtitle="contrôle du SQL" look="gold" size={25} delay={1.3} />
        <Node x={1190} y={474} w={250} h={98} title="Modèle de langue" subtitle="local ou externe" look="grey" size={25} delay={1.4} />

        <Wire d="M190 360V468" ends="both" delay={1.5} flow="both" flowDelay={0.2} />
        {/* The two modules never call each other: what they share is in the base. */}
        <Wire d="M530 360V468" ends="both" delay={1.6} flow="both" flowDelay={0.7} />
        <Note x={548} y={420} delay={1.7}>lit, commande,</Note>
        <Note x={548} y={448} delay={1.7}>écrit ses résultats</Note>
        <Wire d="M965 360V468" ends="both" delay={1.7} flow="both" flowDelay={0.5} />
        <Note x={983} y={432} delay={1.8}>question, réponse</Note>
        <Wire d="M814 523H696" delay={1.8} flow="forward" flowDelay={0.9} />
        <Note x={755} y={508} delay={1.9} anchor="middle">6 vues</Note>
        <Note x={755} y={556} delay={1.9} anchor="middle">lecture</Note>
        <Wire d="M1116 523H1184" ends="both" delay={1.9} flow="both" />

        <Note x={0} y={610} delay={2}>Docker Compose, quatre conteneurs : Odoo, sa base, le service du copilote et son journal.</Note>
      </Svg>
    </SlideFrame>
  );
}

function ModuleBox({ x, name, lines, gold, delay }: { x: number; name: string; lines: string[]; gold?: boolean; delay: number }) {
  const tone = gold ? "ink" : "white";
  return (
    <Appear delay={delay} scale={0.94}>
      <rect x={x} y={164} width={520} height={190} rx={12} fill={gold ? "var(--color-gold-pale)" : "var(--color-teal)"} stroke={gold ? "var(--color-gold)" : undefined} strokeWidth={3} />
      <Label x={x + 30} y={216} size={36} tone={tone} bold>{name}</Label>
      {lines.map((l, i) => <Label key={l} x={x + 30} y={258 + i * 33} size={25} tone={tone}>{l}</Label>)}
    </Appear>
  );
}

const Note = ({ delay, ...label }: { x: number; y: number; delay: number; anchor?: "middle"; children: string }) => (
  <Appear delay={delay} y={0}><Label {...label} tone="muted" /></Appear>
);

export const twoModules: SlideDef = {
  id: "two-modules",
  label: "Deux modules dans Odoo",
  Content,
  notes: [
    "Notre réponse tient en deux modules, tous les deux dans Odoo.",
    { cue: "Montrer Mizan, puis Mizan Copilot" },
    "Mizan agit : il prévoit la demande, règle les seuils, entraîne des agents et crée de vraies commandes. Mizan Copilot informe : on lui pose une question en français, et il répond à partir de la base. L'un propose, l'autre donne de quoi juger la proposition.",
    { cue: "Montrer la ligne du bas" },
    "Leurs pouvoirs sont différents. Mizan peut commander, sous contrôle. Le copilote ne peut que lire.",
    "Les deux modules ne s'appellent pas directement. Mizan enregistre ses résultats dans la base d'Odoo, et le copilote les lit là, avec les droits de l'utilisateur.",
    "Tout ce qui est long ou risqué s'exécute à côté d'Odoo. Les agents s'entraînent dans un processus séparé, pour ne pas bloquer les autres utilisateurs. Le copilote est un service à part : s'il s'arrête, les ventes et les commandes continuent.",
    "Voyons d'abord Mizan.",
  ],
};
