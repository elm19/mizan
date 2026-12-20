import { Appear } from "@/components/diagram/Appear";
import { Node } from "@/components/diagram/Node";
import { Label, Svg } from "@/components/diagram/Svg";
import { Wire } from "@/components/diagram/Wire";
import { Reveal } from "@/components/motion/Reveal";
import { Best, DataTable } from "@/components/ui/DataTable";
import { Points } from "@/components/ui/Points";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { askedQuestions } from "@/data/copilot";
import type { SlideDef } from "@/lib/types";

const ATTEMPTS = [0, 1, 2, 3, 4];
/** Vertical centre of the diagram. */
const MID = 95;

function Content() {
  return (
    <SlideFrame title="Le copilote répond à partir de la base, et se tait quand il doute" className="grid grid-rows-[auto_1fr] gap-[40px]">
      <Svg width={1440} height={190}>
        <Node x={0} y={30} w={190} h={130} title="Question" subtitle="en français" delay={0.3} />
        <Wire d={`M196 ${MID}H244`} delay={0.6} flow="forward" />
        <Node x={250} y={30} w={230} h={130} title="Modèle de langue" subtitle="interrogé 5 fois" look="grey" size={25} delay={0.6} />
        {ATTEMPTS.map((i) => (
          <Wire key={i} d={`M486 ${MID}C515 ${MID} 515 ${MID + (i - 2) * 16} 546 ${MID + (i - 2) * 16}`} ends="none" delay={0.9} flow="forward" flowDelay={i * 0.12} />
        ))}
        {ATTEMPTS.map((i) => <Sheet key={i} x={556 + i * 13} y={4 + i * 10} delay={1 + i * 0.1} />)}
        <Appear delay={1.5} y={0}><Label x={627} y={178} size={24} anchor="middle" bold>5 requêtes SQL</Label></Appear>
        <Wire d={`M712 ${MID}H760`} delay={1.5} flow="forward" flowDelay={0.2} />
        <Node x={766} y={30} w={196} h={130} title="Exécution" subtitle="en lecture seule" look="outline" delay={1.6} />
        <Wire d={`M968 ${MID}H1016`} delay={1.9} flow="forward" flowDelay={0.4} />
        <Node x={1022} y={30} w={196} h={130} title="Comparaison" subtitle="des 5 résultats" look="solid" size={26} delay={1.9} />
        <Wire d="M1224 78L1258 48" delay={2.2} />
        <Wire d="M1224 112L1258 142" delay={2.2} />
        <Node x={1264} y={0} w={176} h={88} title="Réponse" subtitle="ils concordent" size={25} subSize={21} delay={2.4} />
        <Node x={1264} y={102} w={176} h={88} title="Abstention" subtitle="ils divergent" look="gold" size={25} subSize={21} delay={2.55} />
      </Svg>
      <div className="grid grid-cols-[800px_1fr] gap-[70px]">
        <div>
          <DataTable
            delay={1.6}
            head={["Deux questions réellement posées", <>Accord<br />des 5 essais</>, "Issue"]}
            rows={askedQuestions.map((q) => [
              q.question,
              <Agreement key="a" count={q.agreement} />,
              q.answered ? <Best key="i">répond</Best> : <b key="i" className="text-gold-deep">s&apos;abstient</b>,
            ])}
          />
          <Reveal delay={2} className="mt-[16px] text-note text-muted">Avec le modèle externe, il faut au moins 4 essais concordants sur 5.</Reveal>
        </div>
        <Points
          className="gap-[18px]!"
          delay={1.4}
          items={[
            { title: "Les chiffres viennent de la base", text: "Le modèle de langue ne calcule rien, et la requête est toujours affichée." },
            { title: "Deux façons de faire", text: "Le modèle choisit une requête dans un catalogue préparé, ou il écrit lui-même le SQL." },
            // Neutral on purpose: what leaves in external mode depends on the version shown in the demo.
            { title: "Local ou externe", text: "En local, rien ne sort de l'entreprise. En externe, le modèle est plus puissant, mais des données sortent." },
          ]}
        />
      </div>
    </SlideFrame>
  );
}

/** One of the stacked queries. */
const Sheet = ({ x, y, delay }: { x: number; y: number; delay: number }) => (
  <Appear delay={delay}>
    <rect x={x} y={y} width={90} height={96} rx={7} fill="#fff" stroke="var(--color-teal)" strokeWidth={2.5} />
    <Label x={x + 12} y={y + 30} size={20} bold>SQL</Label>
    <path d={`M${x + 12} ${y + 48}h64M${x + 12} ${y + 63}h48M${x + 12} ${y + 78}h58`} stroke="var(--color-teal-mid)" strokeWidth={5} strokeLinecap="round" />
  </Appear>
);

const Agreement = ({ count }: { count: number }) => (
  <span className="inline-flex items-center gap-[7px] whitespace-nowrap">
    {ATTEMPTS.map((i) => <i key={i} className={`size-[16px] rounded-full border-2 ${i < count ? "border-teal bg-teal" : "border-context"}`} />)}
    <span className="ml-[8px]">{count} sur 5</span>
  </span>
);

export const copilotPrinciple: SlideDef = {
  id: "copilot-principle",
  label: "Le principe du copilote",
  module: "copilot",
  Content,
  notes: [
    "Merci Walid. Je vous présente le second module, le copilote. L'acheteur pose sa question en français, et un modèle de langue la traduit en requête SQL.",
    "Le danger, c'est qu'un modèle de langue peut se tromper avec beaucoup d'assurance. Notre réponse : on lui pose la même question cinq fois.",
    { cue: "Suivre le schéma, de gauche à droite" },
    "On exécute les cinq requêtes et on compare leurs résultats. S'ils concordent, on répond ; sinon, le copilote préfère s'abstenir.",
    { cue: "Montrer le tableau" },
    "Pour la ponctualité des fournisseurs, les cinq essais donnent le même résultat : il répond. Pour « Et pour Atlas Steel ? », la question est trop vague, les essais divergent : il s'abstient.",
    "Dans tous les cas, les chiffres viennent de la base, jamais du modèle, et la requête est affichée, donc vérifiable.",
    { jury: "La confiance est la part des cinq essais qui concordent. Le seuil du moteur externe est 0,8." },
  ],
};
