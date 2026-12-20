import { Reveal } from "@/components/motion/Reveal";
import { Screenshot } from "@/components/ui/Screenshot";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { Steps } from "@/components/ui/Steps";
import type { SlideDef } from "@/lib/types";

function Content() {
  return (
    <SlideFrame title="Chaque nuit, la décision devient une vraie commande, et les grosses attendent une personne" className="grid grid-cols-[1fr_740px] gap-[60px]">
      <div>
        <Steps
          pace={0.4}
          items={[
            { title: "L'agent lit la situation du jour", text: "80 tôles en stock, 25,5 consommées par jour" },
            { title: "Il propose une quantité", text: "1 360 tôles" },
            { title: "Odoo crée la demande de prix", text: "P00158 : tôles et tubes regroupés chez Atlas Steel" },
            { title: "Le montant est comparé à la limite", text: "8 186,85 pour une limite de 4 000 : en attente" },
          ]}
        />
        <Reveal delay={2.1} className="mt-[26px] border-t border-line pt-[20px]">
          <h3 className="mb-[6px] text-[28px] font-bold text-teal">Garde-fous</h3>
          Une seule décision par produit, par entrepôt et par jour. Si un agent ne commande rien même avec un stock vide, le Min-Max réglé décide à sa place.
        </Reveal>
      </div>
      <div>
        <Screenshot src="/images/commande.png" alt="Demande de prix P00158 dans Odoo" natural={[2880, 1800]} width={740} height={560} imageWidth={1182} top={-84} delay={0.6} />
        <Reveal delay={1} className="mt-[12px] text-note text-muted">P00158 le 20 décembre, après un second ajout de tubes</Reveal>
      </div>
    </SlideFrame>
  );
}

export const decisionToOrder: SlideDef = {
  id: "decision-to-order",
  label: "De la décision à la commande",
  module: "mizan",
  Content,
  notes: [
    "Une fois entraînés, les agents travaillent dans l'ERP. Une tâche les fait décider chaque nuit, à 3 heures. Voici un exemple enregistré le 19 décembre.",
    { cue: "Suivre les étapes à gauche" },
    "Il reste 80 tôles en stock, et on en consomme 25 par jour : on tient donc trois jours, alors qu'une livraison en prend sept. L'agent propose 1 360 tôles. Odoo crée la demande de prix, avec le bon fournisseur et le bon tarif.",
    "Le montant dépasse la limite, fixée à 4 000 pour la démonstration. La commande reste donc en attente, et c'est l'acheteur qui décide. Le même jour, une autre commande, de 3 726, a été confirmée automatiquement.",
    "Il y a aussi des garde-fous. Un agent qui ne commanderait rien avec un stock vide est jugé peu fiable : une règle classique prend le relais. Côté qualité, les deux modules Odoo ont 281 tests automatiques, et 280 réussissent. Le seul échec est expliqué dans le rapport.",
  ],
};
