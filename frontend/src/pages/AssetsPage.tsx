import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Download,
  Filter,
  GitBranch,
  Grid3X3,
  List,
  Play,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { api, downloadAsset } from "../api";
import { AssetPreview, EmptyState, MetricCard, StatusPill } from "../components/Common";
import type { Asset, AssetStatistics, FrameExtractionMode, ProcessedClipMode, SearchResponse } from "../types";

interface AssetsPageProps {
  token: string;
  onOpenLineage: (assetId: string) => void;
  onOpenPipeline: (executionId: string) => void;
}

export function AssetsPage({ token, onOpenLineage, onOpenPipeline }: AssetsPageProps) {
  const [items, setItems] = useState<Asset[]>([]);
  const [query, setQuery] = useState("");
  const [assetType, setAssetType] = useState("");
  const [status, setStatus] = useState("");
  const [view, setView] = useState<"grid" | "list">("grid");
  const [selected, setSelected] = useState<Asset | null>(null);
  const [total, setTotal] = useState(0);
  const [facets, setFacets] = useState<Record<string, Record<string, number>>>({});
  const [backend, setBackend] = useState("");
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [statistics, setStatistics] = useState<AssetStatistics | null>(null);
  const requestVersion = useRef(0);

  const load = useCallback(
    async (append: boolean, suppliedCursor?: string | null) => {
      const version = ++requestVersion.current;
      setLoading(true);
      setError("");
      try {
        const response = await api<SearchResponse>("/assets/search", token, {
          method: "POST",
          body: JSON.stringify({
            query: query.trim() || null,
            asset_types: assetType ? [assetType] : [],
            statuses: status ? [status] : [],
            page_size: 60,
            cursor: suppliedCursor ?? null,
          }),
        });
        if (version !== requestVersion.current) return;
        setItems((current) => (append ? [...current, ...response.items] : response.items));
        setTotal(response.total);
        setFacets(response.facets);
        setBackend(response.search_backend);
        setCursor(response.next_cursor);
      } catch (caught) {
        if (version === requestVersion.current) {
          setError(caught instanceof Error ? caught.message : "Unable to load assets");
        }
      } finally {
        if (version === requestVersion.current) setLoading(false);
      }
    },
    [assetType, query, status, token],
  );

  useEffect(() => {
    const timer = window.setTimeout(() => void load(false, null), 260);
    return () => window.clearTimeout(timer);
  }, [load]);

  useEffect(() => {
    api<AssetStatistics>("/assets/statistics/summary", token).then(setStatistics).catch(() => undefined);
  }, [token, items.length]);

  const typeOptions = useMemo(
    () =>
      (Object.entries(facets.asset_type ?? {}) as Array<[string, number]>).sort(
        (a, b) => b[1] - a[1],
      ),
    [facets],
  );

  return (
    <div className="page-stack">
      <section className="page-intro">
        <div>
          <span className="eyebrow">CATALOG</span>
          <h2>Every source and derived media asset</h2>
          <p>Search OpenSearch-backed metadata, inspect previews, and move directly into lineage or reprocessing.</p>
        </div>
        <div className="backend-chip"><span />{backend || "search"}</div>
      </section>

      <div className="metric-grid four">
        <MetricCard label="Catalog assets" value={statistics?.total ?? total} note="Tenant scoped" />
        <MetricCard label="Stored data" value={formatBytes(statistics?.total_bytes ?? 0)} note="Metadata source of truth" />
        <MetricCard label="Loaded results" value={items.length} note={`of ${total.toLocaleString()}`} />
        <MetricCard label="Available" value={statistics?.by_status.available ?? 0} note="Ready for delivery" />
      </div>

      <section className="surface search-surface">
        <div className="search-row">
          <label className="search-control">
            <Search size={18} />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Search filename, object key, robot, task, or metadata"
            />
            {query && <button onClick={() => setQuery("")} aria-label="Clear search"><X size={16} /></button>}
          </label>
          <label className="select-control">
            <Filter size={16} />
            <select value={assetType} onChange={(event) => setAssetType(event.target.value)}>
              <option value="">All asset types</option>
              {typeOptions.map(([type, count]) => <option value={type} key={type}>{type.replaceAll("_", " ")} ({count})</option>)}
            </select>
          </label>
          <label className="select-control">
            <SlidersHorizontal size={16} />
            <select value={status} onChange={(event) => setStatus(event.target.value)}>
              <option value="">All statuses</option>
              {Object.entries(facets.status ?? {}).map(([value, count]) => <option value={value} key={value}>{value} ({count})</option>)}
            </select>
          </label>
          <div className="segmented-control" aria-label="Asset layout">
            <button className={view === "grid" ? "selected" : ""} onClick={() => setView("grid")}><Grid3X3 size={16} /></button>
            <button className={view === "list" ? "selected" : ""} onClick={() => setView("list")}><List size={16} /></button>
          </div>
        </div>
      </section>

      {error && <div className="alert error-alert">{error}</div>}
      {!loading && items.length === 0 ? (
        <EmptyState title="No matching assets" message="Adjust the query or filters. New uploads appear here as soon as registration completes." />
      ) : (
        <VirtualAssetCollection
          items={items}
          view={view}
          token={token}
          loading={loading}
          hasMore={Boolean(cursor)}
          onLoadMore={() => cursor && load(true, cursor)}
          onSelect={setSelected}
        />
      )}

      {selected && (
        <AssetDrawer
          asset={selected}
          token={token}
          onClose={() => setSelected(null)}
          onLineage={() => onOpenLineage(selected.id)}
          onPipeline={onOpenPipeline}
        />
      )}
    </div>
  );
}

function VirtualAssetCollection({
  items,
  view,
  token,
  loading,
  hasMore,
  onLoadMore,
  onSelect,
}: {
  items: Asset[];
  view: "grid" | "list";
  token: string;
  loading: boolean;
  hasMore: boolean;
  onLoadMore: () => void;
  onSelect: (asset: Asset) => void;
}) {
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [width, setWidth] = useState(900);
  const viewportHeight = 660;

  useEffect(() => {
    if (!viewportRef.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(viewportRef.current);
    return () => observer.disconnect();
  }, []);

  const columns = view === "list" ? 1 : width > 1180 ? 4 : width > 850 ? 3 : width > 560 ? 2 : 1;
  const rowHeight = view === "list" ? 96 : 294;
  const rowCount = Math.ceil(items.length / columns);
  const startRow = Math.max(0, Math.floor(scrollTop / rowHeight) - 2);
  const endRow = Math.min(rowCount, Math.ceil((scrollTop + viewportHeight) / rowHeight) + 3);
  const visible = items.slice(startRow * columns, endRow * columns);

  const handleScroll = (event: React.UIEvent<HTMLDivElement>) => {
    const node = event.currentTarget;
    setScrollTop(node.scrollTop);
    if (hasMore && !loading && node.scrollHeight - node.scrollTop - node.clientHeight < 500) onLoadMore();
  };

  return (
    <div className="asset-viewport" ref={viewportRef} onScroll={handleScroll} style={{ height: viewportHeight }}>
      <div style={{ height: rowCount * rowHeight + (hasMore ? 80 : 0), position: "relative" }}>
        <div
          className={view === "grid" ? "asset-grid virtual-content" : "asset-list virtual-content"}
          style={{
            transform: `translateY(${startRow * rowHeight}px)`,
            gridTemplateColumns: view === "grid" ? `repeat(${columns}, minmax(0, 1fr))` : undefined,
          }}
        >
          {visible.map((asset) => (
            <button className={`asset-card ${view}`} key={asset.id} onClick={() => onSelect(asset)}>
              <AssetPreview asset={asset} token={token} />
              <div className="asset-card-body">
                <div className="asset-card-title"><strong>{asset.filename}</strong><StatusPill status={asset.status} /></div>
                <p>{String(asset.metadata.robot ?? asset.metadata.task ?? "Robot media pipeline")}</p>
                <div className="asset-card-meta"><span>{formatBytes(asset.size_bytes)}</span><span>{asset.media_type}</span></div>
              </div>
            </button>
          ))}
        </div>
        {loading && <div className="collection-loading">Loading assets…</div>}
        {!hasMore && items.length > 0 && <div className="collection-end">All {items.length.toLocaleString()} loaded results are visible</div>}
      </div>
    </div>
  );
}

function AssetDrawer({
  asset,
  token,
  onClose,
  onLineage,
  onPipeline,
}: {
  asset: Asset;
  token: string;
  onClose: () => void;
  onLineage: () => void;
  onPipeline: (executionId: string) => void;
}) {
  const [processing, setProcessing] = useState(false);
  const [processedClipMode, setProcessedClipMode] = useState<ProcessedClipMode>("preview_30s");
  const [frameExtractionMode, setFrameExtractionMode] = useState<FrameExtractionMode>("representative");
  const [frameIntervalSeconds, setFrameIntervalSeconds] = useState(5);
  const [error, setError] = useState("");

  const startProcessing = async () => {
    setProcessing(true);
    setError("");
    try {
      const execution = await api<{ id: string }>("/pipeline-executions", token, {
        method: "POST",
        body: JSON.stringify({
          source_asset_id: asset.id,
          name: `Reprocess ${asset.filename}`,
          pipeline_type: "standard_media_ingestion",
          processed_clip_mode: processedClipMode,
          frame_extraction_mode: frameExtractionMode,
          frame_interval_seconds: frameExtractionMode === "custom_interval" ? frameIntervalSeconds : null,
        }),
      });
      onPipeline(execution.id);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Unable to start pipeline");
    } finally {
      setProcessing(false);
    }
  };

  return (
    <div className="drawer-backdrop" onMouseDown={onClose}>
      <aside className="asset-drawer" onMouseDown={(event) => event.stopPropagation()}>
        <div className="drawer-header">
          <div><span className="eyebrow">ASSET DETAILS</span><h2>{asset.filename}</h2></div>
          <button className="icon-button" onClick={onClose}><X /></button>
        </div>
        <AssetPreview asset={asset} token={token} eager />
        <div className="drawer-status"><StatusPill status={asset.status} /><span>{asset.asset_type.replaceAll("_", " ")}</span></div>
        <dl className="detail-grid">
          <div><dt>UUID</dt><dd><code>{asset.id}</code></dd></div>
          <div><dt>Size</dt><dd>{formatBytes(asset.size_bytes)}</dd></div>
          <div><dt>Media type</dt><dd>{asset.media_type}</dd></div>
          <div><dt>Version</dt><dd>{asset.object_version}</dd></div>
          <div className="wide"><dt>Object key</dt><dd><code>{asset.object_key}</code></dd></div>
          {asset.checksum_sha256 && <div className="wide"><dt>SHA-256</dt><dd><code>{asset.checksum_sha256}</code></dd></div>}
        </dl>
        <section className="metadata-section"><h3>Metadata</h3><pre>{JSON.stringify(asset.metadata, null, 2)}</pre></section>
        {asset.media_type.startsWith("video/") && (
          <div className="drawer-processing-options">
            <label className="drawer-select-label">
              Processed clip for reprocessing
              <select value={processedClipMode} onChange={(event) => setProcessedClipMode(event.target.value as ProcessedClipMode)}>
                <option value="preview_3s">3-second preview</option>
                <option value="preview_30s">30-second preview</option>
                <option value="full">Full-duration optimized copy</option>
                <option value="none">Do not generate processed clip</option>
              </select>
            </label>
            <label className="drawer-select-label">
              Frame extraction for reprocessing
              <select value={frameExtractionMode} onChange={(event) => setFrameExtractionMode(event.target.value as FrameExtractionMode)}>
                <option value="representative">3 representative frames</option>
                <option value="every_second">1 frame every second</option>
                <option value="custom_interval">Custom interval</option>
                <option value="every_frame">Every source frame</option>
                <option value="none">Do not extract frames</option>
              </select>
            </label>
            {frameExtractionMode === "custom_interval" && (
              <label className="drawer-select-label">
                Interval in seconds
                <input type="number" min="0.1" max="3600" step="0.1" value={frameIntervalSeconds} onChange={(event) => setFrameIntervalSeconds(Math.max(0.1, Number(event.target.value) || 0.1))} />
              </label>
            )}
          </div>
        )}
        {error && <div className="alert error-alert">{error}</div>}
        <div className="drawer-actions">
          <button onClick={() => downloadAsset(asset.id, asset.filename, token)} disabled={asset.status !== "available"}><Download size={17} />Download</button>
          <button className="secondary" onClick={onLineage}><GitBranch size={17} />Lineage</button>
          {(asset.media_type.startsWith("video/") || asset.media_type.startsWith("image/")) && (
            <button className="secondary" onClick={startProcessing} disabled={processing || asset.status === "processing"}><Play size={17} />{processing ? "Starting…" : "Reprocess"}</button>
          )}
        </div>
      </aside>
    </div>
  );
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}
