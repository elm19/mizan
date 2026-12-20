import { CountUp } from "@/components/motion/CountUp";
import { Reveal } from "@/components/motion/Reveal";
import { Wipe } from "@/components/motion/Wipe";
import { Best, DataTable } from "@/components/ui/DataTable";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Legend } from "@/components/ui/Legend";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { costByMethod, historyCost } from "@/data/mizan";
import type { SlideDef } from "@/lib/types";
import { formatNumber } from "@/lib/typography";

const FULL = 560;
const SIMPLE_METHODS = 8;
const bestOf = (column: number) => Math.min(...costByMethod.map((m) => m.values[column]));

function Content() {
  return (
    <SlideFrame title="Le plus grand progrès vient des coûts et des délais réels, pas de la complexité" className="grid grid-cols-[560px_1fr] gap-[80px]">
      <div>
        <Reveal delay={0.3}>Historique des ventes, coût par jour</Reveal>
        <Reveal delay={0.4} className="wide mt-[8px] text-[78px] leading-none font-extrabold text-[#7c8d93]">{formatNumber(historyCost.before, 2)}</Reveal>
        <Wipe to="right" delay={0.5} className="mt-[10px] h-[12px] rounded-r-[4px] bg-context" style={{ width: FULL }} />
        <Reveal delay={0.9} className="mt-[22px]">
          avec les coûts et les délais réels
          <p className="text-note text-muted">délai mesuré sur les réceptions, taux de service déduit des coûts</p>
        </Reveal>
        <Reveal delay={1.1} from="none" className="wide mt-[18px] text-[104px] leading-none font-extrabold text-teal">
          <CountUp from={historyCost.before} value={historyCost.after} decimals={2} delay={1.2} duration={1.8} />
        </Reveal>
        <Wipe to="right" delay={2.2} className="mt-[10px] h-[12px] rounded-r-[4px] bg-teal" style={{ width: (FULL * historyCost.after) / historyCost.before }} />
        <FigureTitle title="Méthode recommandée, dix composants" className="mt-[30px] mb-[10px]" />
        <div className="grid grid-cols-10 gap-[8px]">
          {Array.from({ length: 10 }, (_, i) => (
            <Reveal key={i} from="scale" delay={1.6 + i * 0.06} className={`h-[50px] rounded-[6px] ${i < SIMPLE_METHODS ? "bg-teal" : "bg-gold"}`} />
          ))}
        </div>
        <Legend className="mt-[12px]" items={[{ label: "8 méthodes simples", color: "var(--color-teal)" }, { label: "2 agents", color: "var(--color-gold)" }]} />
      </div>
      <div>
        <DataTable
          delay={0.7}
          head={["Coût par jour", <>Dix<br />composants</>, <>Sans<br />les vis</>, <>Délais<br />irréguliers</>]}
          rows={costByMethod.map((m) => [
            m.label,
            ...m.values.map((v, c) => (v === bestOf(c) ? <Best key={c}>{formatNumber(v, 2)}</Best> : formatNumber(v, 2))),
          ])}
        />
        <Reveal delay={1.4} className="mt-[20px] text-note text-muted">
          En couleur : le moins cher de chaque colonne. L&apos;historique et la prévision sont recalculés chaque mois. Cette seconde comparaison a été conçue après lecture des premiers résultats : elle reste à confirmer sur de nouvelles données.
        </Reveal>
      </div>
    </SlideFrame>
  );
}

export const realProgress: SlideDef = {
  id: "real-progress",
  label: "Le vrai progrès",
  module: "mizan",
  Content,
  notes: [
    "Nous avons donc fait une seconde comparaison, avec nos deux premières méthodes, recalculées chaque mois, et avec les coûts et les délais réels que nous avons vus.",
    { cue: "Montrer les deux grands nombres" },
    "Sur les dix composants, l'historique des ventes, seul, coûte presque 600 par jour. Si on lui donne les vrais coûts et les vrais délais, il passe à 31. C'est de loin le plus grand progrès de ce module.",
    { cue: "Montrer le tableau" },
    "Sans les vis, un produit particulier, la prévision devient même moins chère que les agents : 15,89 contre 16,79.",
    "Les agents gardent un vrai avantage dans un cas : quand les livraisons deviennent très irrégulières, DQN est nettement le meilleur.",
    "Au final, Mizan recommande une méthode simple pour huit composants, et un agent pour deux. Par honnêteté, je précise que cette seconde comparaison n'est pas aveugle : nous connaissions déjà les premiers résultats.",
  ],
};
