export function Legend({ items, className = "" }: { items: { label: string; color: string }[]; className?: string }) {
  return (
    <ul className={`flex gap-[28px] text-note ${className}`}>
      {items.map((i) => (
        <li key={i.label} className="flex items-center gap-[9px]">
          <span className="size-[18px] rounded-[4px]" style={{ background: i.color }} />
          {i.label}
        </li>
      ))}
    </ul>
  );
}
