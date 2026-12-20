const Z = 1.96;

/** Share of right answers with its 95 % Wilson interval, in percent. */
export function rate(right: number, total: number) {
  const p = right / total;
  const d = 1 + Z ** 2 / total;
  const centre = (p + Z ** 2 / (2 * total)) / d;
  const half = (Z * Math.sqrt((p * (1 - p)) / total + Z ** 2 / (4 * total ** 2))) / d;
  return { value: p * 100, low: (centre - half) * 100, high: (centre + half) * 100 };
}
