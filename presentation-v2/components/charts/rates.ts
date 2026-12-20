import { rate } from "@/lib/stats";
import { formatNumber } from "@/lib/typography";

/** A success rate: the name on two lines, then right answers out of a total. */
export type RateRow = {
  label: [string, string];
  right: number;
  total: number;
  color: string;
  /** Dark text inside the bar, for pale colours. */
  darkText?: boolean;
};

/** Exact figures, for the tooltip: the slide itself only shows rounded ones. */
export function rateTip({ label, right, total }: RateRow) {
  const { value, low, high } = rate(right, total);
  return `${label.join(", ")} : ${formatNumber(value, 1)} % (${right} sur ${total}). Intervalle à 95 % : ${formatNumber(low, 1)} à ${formatNumber(high, 1)} %`;
}
