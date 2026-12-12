/** Display formatting. Every number shown in the UI goes through here. */
const BYTE_UNITS = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
const LOCALE = undefined; // the user's locale

/** Binary (IEC) units: 1 KiB = 1024 B. */
export function formatBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes < 0) return "0 B";
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), BYTE_UNITS.length - 1);
  const value = bytes / 1024 ** index;
  return `${value.toFixed(index === 0 ? 0 : value >= 100 ? 0 : 1)} ${BYTE_UNITS[index]}`;
}

/** Splits "1.2 GiB" into value and unit for Stat cards. */
export function bytesParts(bytes: number | null | undefined): [string, string] {
  const [value, unit] = formatBytes(bytes).split(" ");
  return [value, unit];
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${Math.round(seconds % 60)} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export function formatNumber(value: number | null | undefined): string {
  return (value ?? 0).toLocaleString(LOCALE);
}

export function formatCompact(value: number | null | undefined): string {
  return new Intl.NumberFormat(LOCALE, { notation: "compact", maximumFractionDigits: 1 }).format(value ?? 0);
}

export function formatPercent(part: number, whole: number): string {
  if (!whole) return "0%";
  const percent = (part / whole) * 100;
  return `${percent < 1 && percent > 0 ? "<1" : Math.round(percent)}%`;
}

/** "1 asset" / "3 assets". */
export function plural(count: number, singular: string, pluralForm = `${singular}s`): string {
  return `${formatNumber(count)} ${count === 1 ? singular : pluralForm}`;
}

export function formatDateTime(value: string | number | Date | null | undefined): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat(LOCALE, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
}

export function formatTime(value: string | number | Date | null | undefined): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat(LOCALE, { timeStyle: "medium" }).format(new Date(value));
}

/** "just now", "5 min ago", "2 h ago", then a date. */
export function relativeTime(value: string | number | Date | null | undefined, now = Date.now()): string {
  if (!value) return "—";
  const seconds = Math.round((now - new Date(value).getTime()) / 1000);
  if (seconds < 0) return formatDateTime(value);
  if (seconds < 45) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
  if (seconds < 7 * 86400) return `${Math.round(seconds / 86400)} d ago`;
  return formatDateTime(value);
}

/** snake_case / dotted identifiers → "Sentence case". */
export function humanize(value: string | null | undefined): string {
  if (!value) return "";
  const text = value.replace(/[._]+/g, " ").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Kept for the lineage model (lower-case labels). */
export function pretty(value: string): string {
  return value.replaceAll("_", " ");
}

export function truncate(value: string, length: number): string {
  return value.length > length ? `${value.slice(0, length - 1)}…` : value;
}

export function initials(value: string): string {
  return value.split(/\s+/).filter(Boolean).slice(0, 2).map((part) => part[0]?.toUpperCase()).join("") || "WS";
}

/** Upload rate and remaining time from a moving sample. */
export function formatRate(bytesPerSecond: number): string {
  return `${formatBytes(bytesPerSecond)}/s`;
}

const SERVICE_NAMES: Record<string, string> = {
  postgresql: "PostgreSQL",
  postgres: "PostgreSQL",
  redis_cache: "Redis cache",
  redis_broker: "Redis job broker",
  redis: "Redis",
  object_storage: "Object storage",
  s3: "Object storage",
  minio: "Object storage",
  opensearch: "OpenSearch",
  celery: "Job queue",
};

/** Proper product names for infrastructure components. */
export function serviceName(value: string): string {
  return SERVICE_NAMES[value.toLowerCase()] ?? humanize(value);
}
