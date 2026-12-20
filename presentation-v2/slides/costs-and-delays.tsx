import type { ReactNode } from "react";
import { Reveal } from "@/components/motion/Reveal";
import { Best, DataTable } from "@/components/ui/DataTable";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

const costs = [
  { symbol: "h", name: "Stocker", value: "20 %", unit: "de la valeur, par an" },
  { symbol: "p", name: "Manquer", value: "5,00", unit: "par unité manquante" },
  { symbol: "K", name: "Commander", value: "20,00", unit: "par commande" },
];

function Content() {
  return (
    <SlideFrame title="Pour les deux méthodes, Mizan remplace les réglages devinés par les coûts et les délais réels" className="grid grid-cols-[780px_1fr] gap-[60px]">
      <div className="grid content-start gap-[18px]">
        <div className="grid grid-cols-3 gap-[16px]">
          {costs.map((c, i) => (
            <Reveal key={c.symbol} from="scale" delay={0.35 + i * 0.12} className="rounded-[10px] border-2 border-gold bg-gold-pale px-[18px] py-[14px]">
              <p className="font-semibold">{c.name} <span className="text-muted">({c.symbol})</span></p>
              <p className="wide text-[44px] leading-[1.15] font-extrabold text-teal">{c.value}</p>
              <p className="text-[21px] leading-[1.3] text-muted">{c.unit}</p>
            </Reveal>
          ))}
        </div>
        <Formula delay={0.8} name="Taux de service" text="Il n'est plus saisi. Plus une rupture coûte cher face au stockage, plus il monte. D : demande par jour, Q : quantité commandée.">
          p·D / (p·D + h·Q)
        </Formula>
        <Formula delay={1} name="Stock de sécurité" text="Il couvre aussi les retards. L et son écart type s sont mesurés sur les réceptions, au lieu de croire la promesse du fournisseur.">
          z × √(L·σ² + D²·s²)
        </Formula>
        <Reveal delay={1.3} className="text-note text-muted">
          Le prix d&apos;achat ne départage pas les méthodes : toutes achètent ce qui est consommé. Il compte à travers le coût de stockage.
        </Reveal>
      </div>
      <div>
        <DataTable
          delay={0.9}
          head={["Panneau de bambou", <>Réglages<br />saisis</>, <>Coûts et<br />délais réels</>]}
          rows={[
            ["Jours à couvrir", "15", <Best key="d">17</Best>],
            ["Taux de service", "95 %", <Best key="s">99,12 %</Best>],
            ["Stock de sécurité", "151", <Best key="q">354</Best>],
            ["Min", "387", <Best key="a">615</Best>],
            ["Max", "788", <Best key="b">1 023</Best>],
          ]}
        />
        <Reveal delay={1.5} className="mt-[20px] text-note text-muted">
          Bamboo Trading annonce 14 jours. Sur 52 réceptions, il en met 15,1 en moyenne, avec un écart type de 7,3 jours.
        </Reveal>
      </div>
    </SlideFrame>
  );
}

function Formula({ name, text, delay, children }: { name: string; text: string; delay: number; children: ReactNode }) {
  return (
    <Reveal delay={delay} className="rounded-[10px] bg-teal-pale px-[24px] py-[14px]">
      <p className="text-[28px] leading-[1.3] font-semibold"><span className="font-bold text-teal">{name} =</span> {children}</p>
      <p className="mt-[4px] text-[22px] leading-[1.35]">{text}</p>
    </Reveal>
  );
}

export const costsAndDelays: SlideDef = {
  id: "costs-and-delays",
  label: "Les coûts et les délais réels",
  module: "mizan",
  Content,
  notes: [
    "Les deux méthodes ont encore deux réglages devinés : le taux de service, que l'on saisit, et le délai, que le fournisseur promet. Mizan peut remplacer les deux.",
    { cue: "Montrer les trois coûts" },
    "Nous comptons trois coûts : garder une unité en stock, manquer une unité, et passer une commande. Ce sont des valeurs par défaut, modifiables pour chaque produit.",
    { cue: "Montrer les deux formules" },
    "À partir de ces coûts, on calcule le taux de service qui vaut la peine. Et le délai est mesuré sur les livraisons passées, avec son irrégularité.",
    { cue: "Montrer le tableau" },
    "Pour le panneau de bambou, manquer une unité coûte beaucoup plus cher que la garder : le taux passe de 95 à 99 %, et les livraisons sont irrégulières. Le Min passe donc de 387 à 615. Nous verrons dans les résultats que ce changement compte énormément.",
    { jury: "Pour le bambou : h = 0,0015 par jour, p = 5,00 et Q = 407, d'où 99,12 %. Le taux calculé reste entre 50 et 99,9 %. Il faut au moins cinq réceptions pour mesurer un délai, sinon la promesse est gardée. Sur les 354 unités de sécurité, 121 viennent de l'irrégularité des livraisons." },
  ],
};
