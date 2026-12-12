import { useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Check, Copy, Info, XCircle, type LucideIcon } from "lucide-react";
import { Tooltip } from "./Tooltip";

type AlertTone = "info" | "success" | "warning" | "danger";
const ALERT_ICON: Record<AlertTone, LucideIcon> = { info: Info, success: CheckCircle2, warning: AlertTriangle, danger: XCircle };

export function Alert({
  tone = "info",
  title,
  children,
  meta,
  action,
}: {
  tone?: AlertTone;
  title?: ReactNode;
  children?: ReactNode;
  meta?: ReactNode;
  action?: ReactNode;
}) {
  const Icon = ALERT_ICON[tone];
  return (
    <div className="alert" data-tone={tone} role={tone === "danger" ? "alert" : "status"}>
      <Icon size={18} aria-hidden />
      <div className="alert__body">
        {title && <div className="alert__title">{title}</div>}
        {children && <div>{children}</div>}
        {meta && <div className="alert__meta">{meta}</div>}
      </div>
      {action}
    </div>
  );
}

export function EmptyState({ icon: Icon = Info, title, children, action }: { icon?: LucideIcon; title: ReactNode; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty__icon" aria-hidden>
        <Icon size={24} />
      </div>
      <div className="empty__title">{title}</div>
      {children && <p className="empty__text">{children}</p>}
      {action}
    </div>
  );
}

export function Skeleton({ width = "100%", height = 14, radius }: { width?: number | string; height?: number | string; radius?: number }) {
  return <div className="skeleton" style={{ width, height, borderRadius: radius }} aria-hidden />;
}

export function SkeletonRows({ rows = 4, height = 44 }: { rows?: number; height?: number }) {
  return (
    <div className="stack" style={{ gap: 8 }} aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, index) => (
        <Skeleton key={index} height={height} radius={8} />
      ))}
    </div>
  );
}

export function Spinner({ label = "Loading" }: { label?: string }) {
  return <div className="spinner" role="status" aria-label={label} />;
}

/** An identifier shown in full on hover, truncated in place, copyable in one click. */
export function Identifier({ value, short = false }: { value: string; short?: boolean }) {
  const [copied, setCopied] = useState(false);
  const display = short && value.length > 13 ? `${value.slice(0, 8)}…${value.slice(-4)}` : value;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard unavailable (insecure context): the value is still selectable */
    }
  };
  return (
    <span className="ident">
      <Tooltip content={value}>
        <code tabIndex={0}>{display}</code>
      </Tooltip>
      <Tooltip content={copied ? "Copied" : "Copy"}>
        <button type="button" className="control__clear" onClick={copy} aria-label={copied ? "Copied" : `Copy ${value}`}>
          {copied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
        </button>
      </Tooltip>
    </span>
  );
}
