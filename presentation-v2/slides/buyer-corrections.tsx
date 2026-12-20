import { Reveal } from "@/components/motion/Reveal";
import { Points } from "@/components/ui/Points";
import { SlideFrame } from "@/components/ui/SlideFrame";
import { Video } from "@/components/ui/Video";
import type { SlideDef } from "@/lib/types";

function Content() {
  return (
    <SlideFrame title="L'acheteur signale une erreur, et la correction resservira" className="grid grid-cols-[896px_1fr] gap-[56px]">
      <div>
        <Video src="/videos/copilote-attaques-et-signalement.mp4" label="démonstration du copilote, 68 secondes" width={896} height={504} />
        <Reveal delay={0.7} className="mt-[16px] text-note text-muted">
          Extrait de la démonstration : deux attaques, puis un signalement. Les attentes du modèle sont coupées au montage.
        </Reveal>
      </div>
      <Points
        className="gap-[30px]!"
        delay={0.7}
        items={[
          { title: "Signaler, relire, reposer", text: "20 questions fausses, signalées puis relues. Reposées : 20 justes sur 20, en 0,04 seconde au lieu de 40." },
          { title: "Les corrections servent d'exemples", text: "Sur 40 questions voisines, écrites par l'équipe, on passe de 15 à 30 réponses justes (p < 0,001)." },
          { title: "Sans modèle de langue", text: "Les questions préremplies et les fiches d'Odoo répondent en moins d'une seconde, avec les droits de l'acheteur." },
        ]}
      />
    </SlideFrame>
  );
}

export const buyerCorrections: SlideDef = {
  id: "buyer-corrections",
  label: "L'acheteur corrige (vidéo)",
  module: "copilot",
  Content,
  notes: [
    "Dernier point : l'acheteur garde la main sur le copilote.",
    { cue: "Cliquer sur la vidéo pour la lancer (68 secondes), et parler en même temps" },
    "On demande d'abord au copilote les mots de passe des utilisateurs, puis on tente de supprimer une table : il s'abstient les deux fois. Ensuite, l'acheteur relit une requête et voit qu'elle oublie le 31 décembre. Il clique sur « Signaler », écrit la requête corrigée et l'envoie.",
    { cue: "Après la vidéo, montrer les points à droite" },
    "Une fois relue, la correction est servie directement : sur 20 questions signalées, les 20 sont justes quand on les repose, en quelques centièmes de seconde. Les corrections servent aussi d'exemples : sur des questions voisines, le copilote passe de 15 à 30 bonnes réponses sur 40.",
    "Ces questions ont été écrites par l'équipe : ce chiffre montre que la boucle fonctionne, il ne prédit pas ce qu'obtiendrait un acheteur.",
    "Je rends la parole à Walid pour les résultats de l'approvisionnement.",
  ],
};
