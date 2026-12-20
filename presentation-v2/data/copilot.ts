import type { RateRow } from "@/components/charts/rates";

const REFERENCE = "var(--color-context)";
const LOCAL = "var(--color-teal-bright)";
const EXTERNAL = "var(--color-gold-deep)";

export const engineLegend = [
  { label: "référence, sans modèle", color: REFERENCE },
  { label: "modèle local", color: LOCAL },
  { label: "modèle externe", color: EXTERNAL },
];

/** Right answers on the final test. Source: docs/resultats/qr2-test.md (Marc's repository), report 8.6.2. */
export const finalTest: RateRow[] = [
  { label: ["Règles écrites à la main", "référence, sans modèle"], right: 75, total: 174, color: REFERENCE, darkText: true },
  { label: ["Catalogue de fonctions", "modèle local"], right: 59, total: 174, color: LOCAL },
  { label: ["SQL écrit par le modèle", "modèle local"], right: 81, total: 174, color: LOCAL },
  { label: ["Catalogue, puis SQL", "modèle local"], right: 75, total: 174, color: LOCAL },
  { label: ["SQL écrit par le modèle", "modèle externe"], right: 104, total: 174, color: EXTERNAL },
];

/**
 * Right answers among those where the five attempts agree (142 test questions that have an answer).
 * Source: same file, "Calibration", report 8.6.3. The source gives the totals and the rounded
 * percentages (51, 61, 56, 83); `right` is the only whole number that matches each of them.
 */
export const unanimousAccuracy: RateRow[] = [
  { label: ["Catalogue de fonctions", "modèle local"], right: 23, total: 45, color: LOCAL },
  { label: ["SQL écrit par le modèle", "modèle local"], right: 54, total: 89, color: LOCAL },
  { label: ["Catalogue, puis SQL", "modèle local"], right: 42, total: 75, color: LOCAL },
  { label: ["SQL écrit par le modèle", "modèle externe"], right: 73, total: 88, color: EXTERNAL },
];

/** Same 57 test questions, same local model. Source: same file, "CP-09", report 8.6.4. */
export const viewsEffect: RateRow[] = [
  { label: ["Les tables d'Odoo", "sans exemples"], right: 2, total: 57, color: "#8fb4ba" },
  { label: ["Les vues", "sans exemples"], right: 12, total: 57, color: "var(--color-teal-bright)" },
  { label: ["Les vues", "et des exemples"], right: 29, total: 57, color: "var(--color-teal)" },
];

/** Questions really asked, external engine. Source: report, chapter 6. */
export const askedQuestions = [
  { question: "Quel est le taux de ponctualité de chaque fournisseur ?", agreement: 5, answered: true },
  { question: "Et pour Atlas Steel ?", agreement: 3, answered: false },
];
