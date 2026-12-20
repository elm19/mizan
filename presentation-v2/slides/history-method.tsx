import { LineChart } from "@/components/charts/LineChart";
import { Appear } from "@/components/diagram/Appear";
import { Label } from "@/components/diagram/Svg";
import { FigureTitle } from "@/components/ui/FigureTitle";
import { Legend } from "@/components/ui/Legend";
import { Points } from "@/components/ui/Points";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { months, tubeDemand } from "@/data/case-study";
import type { SlideDef } from "@/lib/types";
import { formatNumber } from "@/lib/typography";

const SALES = "var(--color-teal-bright)";
const AVERAGE = "var(--color-gold-deep)";

/** What the method expects each month: the average of the last twelve. */
const lastYear = tubeDemand.slice(-12);
const average = lastYear.reduce((sum, v) => sum + v, 0) / lastYear.length;
const firstAveraged = tubeDemand.length - lastYear.length;

function Content() {
  return (
    <SlideFrame title="Première méthode, l'historique : la demande à venir est la moyenne des douze derniers mois" className="grid grid-cols-[830px_1fr] gap-[70px]">
      <div>
        <FigureTitle title="Demande de tubes d'acier" subtitle="Unités par mois, déduites des ventes de produits finis" className="mb-[10px]" />
        <Legend className="mb-[10px]" items={[{ label: "demande réelle", color: SALES }, { label: "demande attendue par la méthode", color: AVERAGE }]} />
        <LineChart
          width={830} height={440} xDomain={[0, 23.6]} yDomain={[0, 1800]}
          yTicks={[0, 600, 1200, 1800].map((at) => ({ at, label: formatNumber(at) }))}
          xTicks={[{ at: 0, label: "janv. 2025" }, { at: 6, label: "juil." }, { at: 12, label: "janv. 2026" }, { at: 18, label: "juil." }]}
          series={[
            {
              name: "Tubes", color: SALES,
              points: tubeDemand.map((v, i) => [i, v]),
              tips: tubeDemand.map((v, i) => `${months[i % 12]} ${i < 12 ? 2025 : 2026} : ${v} tubes`),
            },
            {
              name: "Moyenne", color: AVERAGE,
              points: [[firstAveraged, average], [23.5, average]],
              tips: ["Début des douze derniers mois", "Même valeur pour les mois à venir"],
            },
          ]}
        >
          {({ x, y }) => (
            <Appear delay={1.8} y={10}>
              <Label x={x(firstAveraged)} y={y(1250)} size={23} bold>{`moyenne : ${formatNumber(average)}`}</Label>
              <Label x={x(21) - 18} y={y(1650)} size={23} anchor="end" bold>novembre : 1 677</Label>
            </Appear>
          )}
        </LineChart>
      </div>
      <Points
        className="gap-[18px]!"
        delay={0.9}
        items={[
          { title: "Le calcul", text: "Les ventes confirmées de douze mois, divisées par le nombre de jours. Chaque jour à venir reçoit cette valeur." },
          { title: "Sa force", text: "Rien à entraîner, et l'acheteur peut refaire le calcul lui-même." },
          { title: "Sa limite", text: "Elle réagit en retard : ici, la moyenne reste un tiers sous la demande de novembre." },
          { title: "Quand la choisir", text: "Demande stable, ou historique trop court pour entraîner un modèle." },
        ]}
      />
    </SlideFrame>
  );
}

export const historyMethod: SlideDef = {
  id: "history-method",
  label: "Méthode 1 : l'historique",
  module: "mizan",
  Content,
  notes: [
    "La première méthode s'appuie uniquement sur le passé. On prend les ventes des douze derniers mois, on fait la moyenne par jour, et on suppose que demain ressemblera à cette moyenne.",
    { cue: "Montrer la ligne de la moyenne, puis la hausse de fin 2026" },
    "Son avantage est sa simplicité : rien à entraîner, et tout le monde peut vérifier. Son défaut se voit ici. Après le lancement d'octobre, on consomme 1 677 tubes en novembre, mais la moyenne en attend environ 1 121. Elle finira par monter, mais trop tard.",
    "Elle convient donc très bien à un produit dont la demande est stable.",
  ],
};
