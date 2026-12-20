/** Steel tubes per month, January 2025 to November 2026, derived from finished-product sales. */
export const tubeDemand = [
  724, 664, 672, 824, 792, 932, 852, 968, 968, 1012, 1016, 872, 956, 948, 968, 972, 1108, 1028, 1080, 1112, 1116, 1615, 1677,
];
export const months = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."];

/** Delivery time in days: announced by the supplier, then observed on average. */
export const leadTimes = [
  { label: "Atlas Steel", before: 7, after: 7.1 },
  { label: "Bamboo Trading", before: 14, after: 15.1 },
  { label: "Global Parts", before: 10, after: 15.7 },
];
