import type { ReactNode } from "react";
import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  CircleDashed,
  Clock3,
  Gauge,
  Loader2,
  OctagonX,
  PauseCircle,
  RefreshCw,
  ShieldCheck,
  Trash2,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { humanize } from "@/shared/lib/format";

export type Tone = "neutral" | "success" | "warning" | "danger" | "info" | "accent" | "primary";

interface StatusSpec {
  tone: Tone;
  icon: LucideIcon;
  label?: string;
  spin?: boolean;
}

/**
 * Every status maps to a tone, an icon AND a text label, so state is never
 * conveyed by colour alone (colour-blind safe).
 */
const STATUS: Record<string, StatusSpec> = {
  available: { tone: "success", icon: CheckCircle2 },
  completed: { tone: "success", icon: CheckCircle2 },
  healthy: { tone: "success", icon: CheckCircle2 },
  normal: { tone: "success", icon: ShieldCheck, label: "Active" },
  active: { tone: "success", icon: CheckCircle2, label: "Active" },
  disabled: { tone: "neutral", icon: Ban, label: "Disabled" },
  running: { tone: "info", icon: Loader2, spin: true },
  processing: { tone: "info", icon: Loader2, spin: true },
  uploading: { tone: "info", icon: Loader2, spin: true },
  finalizing: { tone: "info", icon: Loader2, spin: true },
  verifying: { tone: "info", icon: Loader2, spin: true },
  creating: { tone: "info", icon: Loader2, spin: true, label: "Preparing" },
  queued: { tone: "neutral", icon: Clock3 },
  pending: { tone: "neutral", icon: Clock3 },
  initiated: { tone: "neutral", icon: Clock3, label: "Ready" },
  waiting: { tone: "neutral", icon: CircleDashed },
  skipped: { tone: "neutral", icon: CircleDashed, label: "Not required" },
  paused: { tone: "warning", icon: PauseCircle },
  retrying: { tone: "warning", icon: RefreshCw },
  throttled: { tone: "warning", icon: Gauge },
  degraded: { tone: "warning", icon: AlertTriangle },
  failed: { tone: "danger", icon: XCircle },
  aborted: { tone: "danger", icon: XCircle },
  expired: { tone: "neutral", icon: Clock3 },
  unhealthy: { tone: "danger", icon: XCircle },
  dead_lettered: { tone: "danger", icon: OctagonX, label: "Dead-lettered" },
  suspended: { tone: "danger", icon: OctagonX },
  cancelled: { tone: "neutral", icon: Ban },
  deleted: { tone: "neutral", icon: Trash2 },
};

export function statusTone(status: string): Tone {
  return STATUS[status]?.tone ?? "neutral";
}

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const spec = STATUS[status] ?? { tone: "neutral" as Tone, icon: CircleDashed };
  const Icon = spec.icon;
  return (
    <span className={`badge${spec.spin ? " badge--spin" : ""}`} data-tone={spec.tone}>
      <Icon size={13} aria-hidden />
      {label ?? spec.label ?? humanize(status)}
    </span>
  );
}

export function Badge({ tone = "neutral", icon: Icon, children }: { tone?: Tone; icon?: LucideIcon; children: ReactNode }) {
  return (
    <span className={`badge${Icon ? "" : " badge--plain"}`} data-tone={tone}>
      {Icon && <Icon size={13} aria-hidden />}
      {children}
    </span>
  );
}

/** Small dot + text, for dense lists (health, connection state). Text is mandatory. */
export function StatusDot({ tone, children, pulse }: { tone: Tone; children: ReactNode; pulse?: boolean }) {
  return (
    <span className="row" style={{ gap: 6 }}>
      <span className={`dot${pulse ? " dot--pulse" : ""}`} data-tone={tone} aria-hidden />
      <span>{children}</span>
    </span>
  );
}
