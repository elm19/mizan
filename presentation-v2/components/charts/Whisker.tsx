import { Appear } from "@/components/diagram/Appear";

/** The 95 % interval over a bar. The white edge keeps it readable on any colour. */
export function Whisker({ from, to, at, vertical, delay }: { from: number; to: number; at: number; vertical?: boolean; delay: number }) {
  const cap = 9;
  const d = vertical
    ? `M${at} ${from}V${to}M${at - cap} ${from}H${at + cap}M${at - cap} ${to}H${at + cap}`
    : `M${from} ${at}H${to}M${from} ${at - cap}V${at + cap}M${to} ${at - cap}V${at + cap}`;
  return (
    <Appear delay={delay} y={0}>
      <g fill="none" strokeLinecap="round" pointerEvents="none">
        <path d={d} stroke="#fff" strokeWidth={7} />
        <path d={d} stroke="var(--color-ink)" strokeWidth={3} />
      </g>
    </Appear>
  );
}
