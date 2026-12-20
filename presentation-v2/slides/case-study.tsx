import { LineChart } from "@/components/charts/LineChart";
import { PairedBars } from "@/components/charts/PairedBars";
import { Appear } from "@/components/diagram/Appear";
import { Label } from "@/components/diagram/Svg";
import { Reveal } from "@/components/motion/Reveal";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Legend } from "@/components/ui/Legend";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { leadTimes, months, tubeDemand } from "@/data/case-study";
import type { SlideDef } from "@/lib/types";
import { formatNumber } from "@/lib/typography";

const LAUNCH = 20.5; // between September and October 2026

function Content() {
  return (
    <SlideFrame title="Dans notre cas d'étude, la demande bouge et les délais annoncés ne sont pas toujours tenus" className="grid grid-rows-[1fr_auto] gap-[20px]">
      <div className="grid grid-cols-[830px_1fr] gap-[70px]">
        <div>
          <FigureTitle title="Demande de tubes d'acier" subtitle="Unités par mois, déduites des ventes de produits finis" className="mb-[12px]" />
          <LineChart
            width={830} height={420} xDomain={[0, 22.6]} yDomain={[0, 1800]} emphasizeFrom={21}
            yTicks={[0, 600, 1200, 1800].map((at) => ({ at, label: formatNumber(at) }))}
            xTicks={[{ at: 0, label: "janv. 2025" }, { at: 6, label: "juil." }, { at: 12, label: "janv. 2026" }, { at: 18, label: "juil." }]}
            series={[{
              name: "Tubes", color: "var(--color-teal-bright)",
              points: tubeDemand.map((v, i) => [i, v]),
              tips: tubeDemand.map((v, i) => `${months[i % 12]} ${i < 12 ? 2025 : 2026} : ${v} tubes`),
            }]}
            behind={({ x, plot }) => (
              <Appear delay={1.6} y={0}>
                <rect x={x(LAUNCH)} y={plot.top} width={830 - x(LAUNCH)} height={plot.bottom - plot.top} fill="var(--color-gold-pale)" />
              </Appear>
            )}
          >
            {({ x, y }) => (
              <Appear delay={1.8} y={10}>
                <Label x={x(LAUNCH) - 14} y={y(1620)} anchor="end" bold>octobre 2026 :</Label>
                <Label x={x(LAUNCH) - 14} y={y(1620) + 28} anchor="end">un nouveau produit est lancé</Label>
              </Appear>
            )}
          </LineChart>
        </div>
        <div>
          <FigureTitle title="Délai de livraison" subtitle="En jours, par fournisseur" className="mb-[12px]" />
          <Legend className="mb-[14px]" items={[{ label: "annoncé", color: "var(--color-context)" }, { label: "observé en moyenne", color: "var(--color-teal-bright)" }]} />
          <PairedBars rows={leadTimes} names={{ before: "annoncé", after: "observé" }} width={520} max={16} delay={0.8} />
        </div>
      </div>
      <Reveal delay={1.2} className="border-t border-line pt-[14px] text-note text-muted">
        Entreprise de mobilier de bureau, données générées : 23 produits dont 10 composants achetés, 3 fournisseurs, 2 055 commandes sur 3 ans.
      </Reveal>
    </SlideFrame>
  );
}

export const caseStudy: SlideDef = {
  id: "case-study",
  label: "Le cas d'étude",
  Content,
  notes: [
    "Pour travailler, nous avons construit une entreprise de démonstration qui fabrique du mobilier de bureau : 23 produits, 3 fournisseurs et trois ans de ventes. Je précise tout de suite que ces données sont générées. Elles ne viennent pas d'une entreprise réelle.",
    { cue: "Montrer la courbe à gauche" },
    "Voici la demande de tubes d'acier. Elle était d'environ 28 tubes par jour en 2025. Elle monte à 57 fin 2026, parce qu'un nouveau produit est lancé en octobre. Gardez ce tube en tête, il va jouer un rôle important dans les résultats.",
    { cue: "Montrer les délais à droite" },
    "Deuxième difficulté : les délais. Global Parts annonce 10 jours, mais il en met presque 16 en moyenne. Une règle qui croit la promesse du fournisseur commande donc trop tard.",
  ],
};
