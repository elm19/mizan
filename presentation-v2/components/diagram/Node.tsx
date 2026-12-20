import { Appear } from "./Appear";
import { Label } from "./Svg";

const STYLES = {
  pale: { fill: "var(--color-teal-pale)", text: "ink", sub: "muted" },
  solid: { fill: "var(--color-teal)", text: "white", sub: "white" },
  gold: { fill: "var(--color-gold-pale)", stroke: "var(--color-gold)", text: "ink", sub: "muted" },
  outline: { fill: "#fff", stroke: "var(--color-teal)", text: "ink", sub: "muted" },
  grey: { fill: "#e3e9ea", text: "ink", sub: "muted" },
  dark: { fill: "var(--color-ink)", text: "white", sub: "white" },
} as const;

type Props = {
  x: number;
  y: number;
  w: number;
  h: number;
  title: string;
  subtitle?: string;
  look?: keyof typeof STYLES;
  size?: number;
  subSize?: number;
  delay?: number;
};

/** A titled box for diagrams, text centred. */
export function Node({ x, y, w, h, title, subtitle, look = "pale", size = 27, subSize = 22, delay = 0 }: Props) {
  const s = STYLES[look];
  const cx = x + w / 2;
  const cy = y + h / 2;
  return (
    <Appear delay={delay} scale={0.94}>
      <rect x={x} y={y} width={w} height={h} rx={12} fill={s.fill} stroke={"stroke" in s ? s.stroke : undefined} strokeWidth={3} />
      <Label x={cx} y={subtitle ? cy - 5 : cy + size * 0.35} size={size} anchor="middle" tone={s.text} bold>
        {title}
      </Label>
      {subtitle && (
        <Label x={cx} y={cy + 28} size={subSize} anchor="middle" tone={s.sub}>
          {subtitle}
        </Label>
      )}
    </Appear>
  );
}
