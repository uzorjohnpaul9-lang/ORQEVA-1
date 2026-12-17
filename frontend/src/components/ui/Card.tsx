import { clsx } from "clsx";
import type { ReactNode } from "react";

interface CardProps {
  children: ReactNode;
  className?: string;
  padding?: boolean;
  /** Lift + brighten border on hover. Use for clickable cards. */
  interactive?: boolean;
}

export function Card({ children, className, padding = true, interactive = false }: CardProps) {
  return (
    <div
      className={clsx(
        "relative bg-bg-secondary border border-border rounded-2xl shadow-[inset_0_1px_0_rgba(255,255,255,0.03)] transition-[transform,border-color,box-shadow] duration-200 ease-out",
        padding && "p-5",
        interactive && "hover:-translate-y-0.5 hover:border-border-light hover:shadow-lg hover:shadow-black/30",
        className
      )}
    >
      {children}
    </div>
  );
}

export function CardHeader({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={clsx("flex items-center justify-between gap-3 mb-4", className)}>{children}</div>;
}

export function CardTitle({ children }: { children: ReactNode }) {
  return <h3 className="text-sm font-semibold tracking-wide text-text-primary">{children}</h3>;
}

export function StatCard({ label, value, change, changeTone, icon }: { label: string; value: ReactNode; change?: string; changeTone?: "up" | "down"; icon?: ReactNode }) {
  const isPositive = changeTone ? changeTone === "up" : change && !change.startsWith("-");
  return (
    <Card>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[11px] font-medium uppercase tracking-[0.08em] text-text-muted">{label}</p>
          <p className="mt-1.5 truncate text-2xl font-semibold tracking-tight tabular-nums">{value}</p>
          {change && (
            <p
              className={clsx(
                "mt-2 inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold tabular-nums",
                isPositive ? "bg-green-dim text-green" : "bg-red-dim text-red"
              )}
            >
              {change}
            </p>
          )}
        </div>
        {icon && <div className="shrink-0 text-text-muted/80">{icon}</div>}
      </div>
    </Card>
  );
}
