import type { HTMLAttributes, ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { InfoTip } from "./Tooltip";
import type { Tone } from "./Status";

interface CardProps extends Omit<HTMLAttributes<HTMLElement>, "title"> {
  title?: ReactNode;
  icon?: LucideIcon;
  info?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  footer?: ReactNode;
  flush?: boolean;
  /** Numbered step in a multi-step form; shown instead of the icon. */
  step?: number;
  as?: "section" | "article" | "div";
}

export function Card({ title, icon: Icon, info, subtitle, actions, footer, flush, step, as: Tag = "section", className, children, ...rest }: CardProps) {
  return (
    <Tag className={["card", className].filter(Boolean).join(" ")} {...rest}>
      {(title || actions) && (
        <header className="card__header">
          {step !== undefined ? (
            <span className="card__step" aria-hidden>{step}</span>
          ) : (
            Icon && <span className="card__icon" aria-hidden><Icon size={17} /></span>
          )}
          <div className="card__heading">
            {title && (
              <h2 className="card__title">
                {step !== undefined && <span className="sr-only">Step {step}: </span>}
                <span className="truncate">{title}</span>
                {info && <InfoTip>{info}</InfoTip>}
              </h2>
            )}
            {subtitle && <div className="card__subtitle">{subtitle}</div>}
          </div>
          {actions && <div className="card__actions">{actions}</div>}
        </header>
      )}
      <div className={flush ? "card__body card__body--flush" : "card__body"}>{children}</div>
      {footer && <footer className="card__footer">{footer}</footer>}
    </Tag>
  );
}

export function PageHeader({ title, description, info, actions }: { title: ReactNode; description?: ReactNode; info?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-header">
      <div style={{ minWidth: 0 }}>
        <h1 className="page-header__title">
          {title}
          {info && <InfoTip size={17}>{info}</InfoTip>}
        </h1>
        {description && <p className="page-header__desc">{description}</p>}
      </div>
      {actions && <div className="page-header__actions">{actions}</div>}
    </div>
  );
}

/** A labelled number. Value and unit are separate so units are never missing. */
export function Stat({
  label,
  value,
  unit,
  note,
  info,
  icon: Icon,
  tone = "primary",
  loading,
}: {
  label: ReactNode;
  value: ReactNode;
  unit?: ReactNode;
  note?: ReactNode;
  info?: ReactNode;
  icon?: LucideIcon;
  tone?: Tone;
  loading?: boolean;
}) {
  return (
    <div className="card">
      <div className="stat" data-tone={tone}>
        <div className="stat__head">
          <span className="stat__label">
            {label}
            {info && <InfoTip>{info}</InfoTip>}
          </span>
          {Icon && (
            <span className="stat__icon" data-tone={tone} aria-hidden>
              <Icon size={17} />
            </span>
          )}
        </div>
        {loading ? (
          <div className="skeleton" style={{ height: 30, width: "55%" }} />
        ) : (
          <div className="stat__value">
            <span>{value}</span>
            {unit && <span className="stat__unit">{unit}</span>}
          </div>
        )}
        {note && <div className="stat__note">{note}</div>}
      </div>
    </div>
  );
}

/** Linear progress with an explicit label and value (never a bare bar). */
export function Progress({
  value,
  label,
  valueLabel,
  tone,
  size = "md",
  indeterminate,
}: {
  value: number;
  label?: ReactNode;
  valueLabel?: ReactNode;
  tone?: Tone;
  size?: "sm" | "md";
  indeterminate?: boolean;
}) {
  const clamped = Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0));
  const rounded = Math.round(clamped);
  return (
    <div className={["progress", size === "sm" && "progress--sm", indeterminate && "progress--indeterminate"].filter(Boolean).join(" ")} data-tone={tone}>
      {(label || valueLabel) && (
        <div className="progress__meta">
          <span>{label}</span>
          <strong className="num">{valueLabel ?? `${rounded}%`}</strong>
        </div>
      )}
      <div
        className="progress__track"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={indeterminate ? undefined : rounded}
        aria-label={typeof label === "string" ? label : "Progress"}
      >
        <div className="progress__bar" style={{ width: `${clamped}%` }} />
      </div>
    </div>
  );
}

export interface KeyValueItem {
  label: ReactNode;
  value: ReactNode;
  info?: ReactNode;
}

export function KeyValue({ items }: { items: KeyValueItem[] }) {
  return (
    <dl className="kv">
      {items.map((item, index) => (
        <div className="kv__row" key={index}>
          <dt>
            {item.label}
            {item.info && <InfoTip>{item.info}</InfoTip>}
          </dt>
          <dd>{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export interface TabItem<T extends string> {
  value: T;
  label: ReactNode;
  count?: number;
  icon?: LucideIcon;
}

export function Tabs<T extends string>({ value, onChange, items, label }: { value: T; onChange: (value: T) => void; items: Array<TabItem<T>>; label: string }) {
  return (
    <div className="tabs" role="tablist" aria-label={label}>
      {items.map((item) => {
        const Icon = item.icon;
        return (
          <button type="button" role="tab" key={item.value} aria-selected={item.value === value} onClick={() => onChange(item.value)}>
            {Icon && <Icon size={15} aria-hidden />}
            {item.label}
            {item.count !== undefined && <span className="tabs__count">{item.count.toLocaleString()}</span>}
          </button>
        );
      })}
    </div>
  );
}
