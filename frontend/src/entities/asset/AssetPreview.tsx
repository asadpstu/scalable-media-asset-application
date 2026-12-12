import { useEffect, useRef, useState } from "react";
import { FileAudio, FileBox, FileImage, Film, ImageOff } from "lucide-react";
import type { Asset, PreviewResponse } from "@/entities";
import { assetsApi } from "@/entities/asset/api";

function iconFor(mediaType: string) {
  if (mediaType.startsWith("video/")) return Film;
  if (mediaType.startsWith("image/")) return FileImage;
  if (mediaType.startsWith("audio/")) return FileAudio;
  return FileBox;
}

/** Lazily loads a preview only when it scrolls near the viewport. */
export function AssetPreview({ asset, token, eager = false, controls = false }: { asset: Asset; token: string; eager?: boolean; controls?: boolean }) {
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
      { rootMargin: "240px" },
    );
    observer.observe(containerRef.current);
    return () => observer.disconnect();
  }, [eager]);

  useEffect(() => {
    if (!visible || asset.status !== "available") return;
    let active = true;
    setFailed(false);
    assetsApi
      .preview(token, asset.id)
      .then((result) => active && setPreview(result))
      .catch(() => active && setFailed(true));
    return () => {
      active = false;
    };
  }, [asset.id, asset.status, token, visible]);

  let visual;
  if (preview && !failed && preview.media_type.startsWith("image/")) {
    visual = <img src={preview.url} alt={`Preview of ${asset.filename}`} loading="lazy" onError={() => setFailed(true)} />;
  } else if (preview && !failed && preview.media_type.startsWith("video/")) {
    visual = <video src={preview.url} muted playsInline preload="metadata" controls={controls} onError={() => setFailed(true)} aria-label={`Preview of ${asset.filename}`} />;
  } else {
    const Icon = failed ? ImageOff : iconFor(asset.media_type);
    visual = (
      <span className="preview__placeholder">
        <Icon size={30} aria-hidden />
        <span>{failed ? "No preview" : asset.status === "available" ? "" : "Preview after processing"}</span>
      </span>
    );
  }

  return (
    <div ref={containerRef} className="preview">
      {visual}
    </div>
  );
}
