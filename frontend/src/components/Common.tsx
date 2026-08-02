import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Box,
  CheckCircle2,
  Clock3,
  FileImage,
  Film,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { api } from "../api";
import type { Asset, PreviewResponse } from "../types";

export function MetricCard({
  label,
  value,
  note,
  icon,
}: {
  label: string;
  value: React.ReactNode;
  note?: string;
  icon?: React.ReactNode;
}) {
  return (
    <div className="metric-card">
      <div className="metric-icon">{icon}</div>
      <div>
        <span>{label}</span>
        <strong>{value}</strong>
        {note && <small>{note}</small>}
      </div>
    </div>
  );
}

export function StatusPill({ status }: { status: string }) {
  const Icon =
    status === "completed" || status === "available"
      ? CheckCircle2
      : status === "failed"
        ? AlertTriangle
        : status === "running" || status === "processing" || status === "verifying"
          ? Loader2
          : status === "queued" || status === "uploading"
            ? Clock3
            : RefreshCw;
  return (
    <span className={`status-pill status-${status}`}>
      <Icon size={13} className={status === "running" || status === "processing" ? "spin" : ""} />
      {status.replaceAll("_", " ")}
    </span>
  );
}

export function ProgressBar({ value, compact = false }: { value: number; compact?: boolean }) {
  return (
    <div className={`progress-track ${compact ? "compact" : ""}`}>
      <div style={{ width: `${Math.max(0, Math.min(value, 100))}%` }} />
      {!compact && <span>{Math.round(value)}%</span>}
    </div>
  );
}

export function EmptyState({
  title,
  message,
  action,
}: {
  title: string;
  message: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="empty-state">
      <Box size={42} />
      <h3>{title}</h3>
      <p>{message}</p>
      {action}
    </div>
  );
}

export function AssetPreview({
  asset,
  token,
  eager = false,
}: {
  asset: Asset;
  token: string;
  eager?: boolean;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [visible, setVisible] = useState(eager);
  const [preview, setPreview] = useState<PreviewResponse | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (eager || !containerRef.current) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: "220px" },
    );
    observer.observe(containerRef.current);
    return () => observer.disconnect();
  }, [eager]);

  useEffect(() => {
    if (!visible || asset.status !== "available") return;
    let active = true;
    api<PreviewResponse>(`/assets/${asset.id}/preview`, token)
      .then((result) => active && setPreview(result))
      .catch(() => active && setFailed(true));
    return () => {
      active = false;
    };
  }, [asset.id, asset.status, token, visible]);

  const visual = (() => {
    if (!visible || !preview) {
      const Icon = asset.media_type.startsWith("video/") ? Film : FileImage;
      return <Icon size={34} />;
    }
    if (preview.media_type.startsWith("image/")) {
      return <img src={preview.url} alt={`Preview of ${asset.filename}`} onError={() => setFailed(true)} />;
    }
    if (preview.media_type.startsWith("video/")) {
      return <video src={preview.url} muted playsInline preload="metadata" />;
    }
    return <FileImage size={34} />;
  })();

  return (
    <div ref={containerRef} className={`asset-preview-panel ${failed ? "preview-failed" : ""}`}>
      {visual}
      <div className="preview-label">{asset.asset_type.replaceAll("_", " ")}</div>
    </div>
  );
}
