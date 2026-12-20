/** Validation cost per day while training on the steel tube: [thousands of simulated days, cost]. */
export const learningCurves: Record<"ppo" | "dqn", [number, number][]> = {
  ppo: [[0, 151.09], [17.28, 151.09], [34.56, 10.37], [51.84, 1.65], [69.12, 1.68], [86.4, 1.76], [103.68, 1.75], [120.96, 1.77], [138.24, 1.77], [155.52, 1.78], [172.8, 1.78], [190.08, 1.75], [203.04, 1.71]],
  dqn: [[0, 91.89], [8, 134.57], [16, 1.94], [24, 1.95], [32, 1.97], [40, 2.71], [48, 2.57], [56, 2.07], [64, 2.1], [72, 2.06], [80, 1.94], [88, 2.07], [96, 2.01], [104, 2.03], [112, 1.98], [120, 2.01]],
};

/** Cost per day on the six unseen months: [tuned Min-Max, DQN, PPO]. */
export const costWithoutTube = [
  { label: "Dix composants", values: [34.56, 19.89, 19.44] },
  { label: "Sans le tube", values: [17.9, 17.49, 17.57] },
  { label: "Sans le tube ni le coussin", values: [13.81, 15.66, 15.79] },
];

/** Cost per day: [ten components, without screws, irregular deliveries]. */
export const costByMethod: { label: string; values: [number, number, number] }[] = [
  { label: "Min-Max réglé une fois", values: [34.56, 33.76, 85.48] },
  { label: "Historique, coûts et délais réels", values: [31.39, 18.22, 43.14] },
  { label: "Prévision, coûts et délais réels", values: [28.0, 15.89, 41.65] },
  { label: "Agent DQN", values: [19.89, 18.85, 25.64] },
  { label: "Agent PPO", values: [19.44, 16.79, 54.05] },
];

/** Sales-history method, before and after using real costs and lead times. */
export const historyCost = { before: 598.65, after: 31.39 };

const BETTER = "var(--color-teal-bright)";
const SAME = "var(--color-context)";
const WORSE = "var(--color-gold-deep)";

export const gainLegend = [
  { label: "prévision utile", color: BETTER },
  { label: "presque égale", color: SAME },
  { label: "moyenne meilleure", color: WORSE },
];

/** Error avoided by the regression compared with the average, on the hidden 20 % of sales, in percent. Source: report, chapter 4. */
export const forecastGain = [
  { label: "Armoire à dossiers", value: 94.7, color: BETTER },
  { label: "Chaise ergonomique", value: 87.6, color: BETTER },
  { label: "Table de jardin", value: 81.6, color: BETTER },
  { label: "Jus d'orange", value: 60.1, color: BETTER },
  { label: "Croissant", value: 3.6, color: SAME },
  { label: "Bureau de direction", value: -63.4, color: WORSE },
];

/** Cost per day, from `costByMethod`: [forecast with real costs and delays, DQN, PPO]. */
const compared = costByMethod.slice(2);
export const simpleOrAgent = [
  { label: "Sans les vis", values: compared.map((m) => m.values[1]) },
  { label: "Dix composants", values: compared.map((m) => m.values[0]) },
  { label: "Livraisons irrégulières", values: compared.map((m) => m.values[2]) },
];
