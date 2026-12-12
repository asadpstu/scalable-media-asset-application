import type { ReactNode } from "react";
import { formatNumber, formatPercent } from "@/shared/lib/format";

export interface BarDatum {
  key: string;
  label: ReactNode;
  value: number;
  /** Optional icon or badge rendered before the label (keeps meaning beyond colour). */
  marker?: ReactNode;
}

/**
 * Horizontal bar list: every bar carries its label, count and share as text,
 * so it reads correctly without colour and with a screen reader.
 */
export function BarList({ data, emptyText = "No data yet", onSelect }: { data: BarDatum[]; emptyText?: string; onSelect?: (key: string) => void }) {
  const total = data.reduce((sum, item) => sum + item.value, 0);
  const max = Math.max(1, ...data.map((item) => item.value));
  if (!data.length || !total) return <p className="muted">{emptyText}</p>;
  return (
    <ul className="barlist">
      {data.map((item) => {
        const content = (
          <>
            <span className="barlist__label">
              {item.marker}
              <span className="truncate">{item.label}</span>
            </span>
            <span className="barlist__value num">
              {formatNumber(item.value)} <span className="muted">· {formatPercent(item.value, total)}</span>
            </span>
            <span className="barlist__track" aria-hidden>
              <span className="barlist__bar" style={{ width: `${(item.value / max) * 100}%` }} />
            </span>
          </>
        );
        return (
          <li key={item.key}>
            {onSelect ? (
              <button type="button" className="barlist__row barlist__row--action" onClick={() => onSelect(item.key)}>
                {content}
              </button>
            ) : (
              <div className="barlist__row">{content}</div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** "used / limit" meter with the numbers always written out. */
export function Meter({ label, used, limit, format = formatNumber, info }: { label: ReactNode; used: number; limit: number; format?: (value: number) => string; info?: ReactNode }) {
  const percent = limit > 0 ? (used / limit) * 100 : 0;
  const tone = percent >= 90 ? "danger" : percent >= 75 ? "warning" : undefined;
  return (
    <div className="meter">
      <div className="meter__head">
        <span className="row" style={{ gap: 4 }}>{label}{info}</span>
        <span className="num">
          <strong>{format(used)}</strong> <span className="muted">of {format(limit)}</span>
        </span>
      </div>
      <div className="progress progress--sm" data-tone={tone}>
        <div className="progress__track" role="meter" aria-valuemin={0} aria-valuemax={limit} aria-valuenow={used} aria-label={typeof label === "string" ? label : "Usage"}>
          <div className="progress__bar" style={{ width: `${Math.min(100, percent)}%` }} />
        </div>
      </div>
      <div className="meter__foot muted num">{formatPercent(used, limit)} used{tone === "danger" ? " · near the limit" : tone === "warning" ? " · getting close" : ""}</div>
    </div>
  );
}
