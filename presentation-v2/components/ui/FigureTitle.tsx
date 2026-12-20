import type { ReactNode } from "react";

export function FigureTitle({ title, subtitle, className = "" }: { title: ReactNode; subtitle?: ReactNode; className?: string }) {
  return (
    <div className={className}>
      <p className="text-copy font-bold">{title}</p>
      {subtitle && <p className="mt-[2px] text-[21px] text-muted">{subtitle}</p>}
    </div>
  );
}
