const NBSP = "\u00a0";

/** French typography: curly apostrophes and non-breaking spaces, so slides can be typed plainly. */
export function french(text: string) {
  return text
    .replace(/ ([:;?!»%])/g, `${NBSP}$1`)
    .replace(/'/g, "\u2019")
    .replace(/« /g, `«${NBSP}`)
    .replace(/(\d) (?=\d{3}(?!\d))/g, `$1${NBSP}`);
}

/** Applies `french` to every text node under `root`. */
export function applyFrenchTypography(root: Element) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode as Text;
    const next = french(node.data);
    if (next !== node.data) node.data = next;
  }
}

/** 1234.5 -> "1 234,50" */
export function formatNumber(value: number, decimals = 0) {
  return value
    .toLocaleString("fr-FR", { minimumFractionDigits: decimals, maximumFractionDigits: decimals })
    .replace(/\u202f/g, NBSP);
}
