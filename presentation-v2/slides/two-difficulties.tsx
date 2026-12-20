import { Balance } from "@/components/diagram/Balance";
import { Label, Svg } from "@/components/diagram/Svg";
import { Wire } from "@/components/diagram/Wire";
import { Reveal } from "@/components/motion/Reveal";
import { Callout } from "@/components/ui/Callout";
import { SlideFrame } from "@/components/ui/SlideFrame";
import type { SlideDef } from "@/lib/types";

const TABLES = 605;
const COLUMNS = 55;
/** The few tables that hold the answer. */
const FOUND = new Set([137, 318, 486]);

function Content() {
  return (
    <SlideFrame title="L'acheteur a deux difficultés : décider quoi commander, et trouver les faits pour en juger" className="grid grid-rows-[1fr_auto] gap-[26px]">
      <div className="grid grid-cols-2 gap-[80px]">
        <div>
          <Heading>Décider</Heading>
          <Svg width={620} height={306}>
            <g transform="translate(310 44)">
              <path d="M0 0V242M-65 242H65" stroke="var(--color-teal)" strokeWidth={6} strokeLinecap="round" />
              <Balance tilt={-7} delay={1.1} damping={3} arm={190} drop={104} pan={66} stroke="var(--color-teal)" panColor="var(--color-teal)" left={<Boxes />} right={<MissingBox />} />
              <circle cy={-14} r={12} fill="var(--color-gold)" />
            </g>
            <Label x={120} y={270} size={26} anchor="middle" bold>Trop</Label>
            <Label x={120} y={299} size={23} anchor="middle" tone="muted">capital immobilisé</Label>
            <Label x={500} y={270} size={26} anchor="middle" bold>Trop peu</Label>
            <Label x={500} y={299} size={23} anchor="middle" tone="muted">ventes perdues</Label>
          </Svg>
          <Reveal delay={0.5} className="mt-[20px]">
            La règle Min-Max d&apos;Odoo ne dit pas comment choisir ses deux seuils. On les saisit à la main, et ils vieillissent.
          </Reveal>
        </div>
        <div>
          <Heading>Comprendre</Heading>
          <div className="h-[306px]">
            <Callout delay={0.6} className="px-[24px] py-[14px] text-[26px]">Quels sont les articles en rupture de stock ?</Callout>
            <Svg width={680} height={52}><Wire d="M340 6V46" delay={1} /></Svg>
            <Svg width={680} height={150} className="mt-[8px]">
              {Array.from({ length: TABLES }, (_, i) => {
                const column = i % COLUMNS;
                const row = Math.floor(i / COLUMNS);
                const wave = `${1.1 + (Math.abs(column - 27) + row) * 0.022}s`;
                const found = FOUND.has(i);
                return (
                  <rect
                    key={i} x={column * 12.4} y={row * 13.6} width={9} height={10} rx={1.5}
                    className={`fill-[#8fb4ba] ${found ? "animate-found" : "animate-cell"}`}
                    style={{ animationDelay: found ? `${wave}, 2.2s` : wave }}
                  />
                );
              })}
            </Svg>
          </div>
          <Reveal delay={0.6} className="mt-[20px]">
            La réponse est dans la base : 605 tables et 5 958 colonnes aux noms techniques. Il faut savoir où chercher.
          </Reveal>
        </div>
      </div>
      <Reveal delay={1.3} className="border-t-[3px] border-gold pt-[18px] text-[28px]">
        <b className="text-teal">Notre question :</b> comment aider à décider et donner accès aux faits, en laissant le dernier mot à l&apos;acheteur ?
      </Reveal>
    </SlideFrame>
  );
}

const Heading = ({ children }: { children: string }) => (
  <Reveal delay={0.3}><h3 className="mb-[16px] text-lead font-bold text-teal">{children}</h3></Reveal>
);

/** Boxes land on the pan one after the other. */
const Boxes = () => (
  <g fill="var(--color-gold)">
    {[[-42, -36], [2, -36], [-20, -74]].map(([x, y], i) => (
      <rect key={i} x={x} y={y} width={40} height={34} rx={3} className="animate-drop" style={{ animationDelay: `${0.8 + i * 0.18}s` }} />
    ))}
  </g>
);
const MissingBox = () => (
  <rect x={-20} y={-38} width={40} height={34} rx={3} fill="none" stroke="var(--color-gold)" strokeWidth={3} strokeDasharray="7 5" />
);

export const twoDifficulties: SlideDef = {
  id: "two-difficulties",
  label: "Deux difficultés",
  Content,
  notes: [
    "Une personne qui achète pour une entreprise rencontre deux difficultés.",
    { cue: "Montrer la balance à gauche" },
    "La première est de décider. Si on commande trop, on immobilise de l'argent. Trop peu, et on perd des ventes. Odoo propose la règle Min-Max : sous un minimum, on remonte à un maximum. Mais il ne dit pas comment choisir ces deux nombres.",
    { cue: "Montrer la grille à droite : chaque case est une table" },
    "La seconde est de comprendre. Une question simple, comme « quels articles sont en rupture ? », a sa réponse quelque part dans la base. Mais cette base contient 605 tables. Sans connaître les écrans ou le SQL, on ne la trouve pas vite.",
    "Et les deux sont liées : sans les faits, on ne peut pas juger une proposition de commande. D'où notre question : comment aider à décider et donner accès aux faits, en laissant le dernier mot à l'acheteur ?",
  ],
};
