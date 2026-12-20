/** Bar anchored on its left edge, rounded at the data end. */
export const barRight = (x: number, y: number, w: number, h: number, r = 5) =>
  `M${x} ${y}H${x + w - r}Q${x + w} ${y} ${x + w} ${y + r}V${y + h - r}Q${x + w} ${y + h} ${x + w - r} ${y + h}H${x}Z`;

/** Column anchored on its base, rounded at the top. */
export const barUp = (x: number, y: number, w: number, h: number, r = 5) =>
  `M${x} ${y + h}V${y + r}Q${x} ${y} ${x + r} ${y}H${x + w - r}Q${x + w} ${y} ${x + w} ${y + r}V${y + h}Z`;
