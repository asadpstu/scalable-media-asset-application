import React, { useEffect, useMemo, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Boxes,
  ChevronLeft,
  ChevronRight,
  FileJson,
  Film,
  GitBranch,
  Group,
  Image as ImageIcon,
  Images,
  Layers3,
  LocateFixed,
  Route,
  Search,
  Settings2,
  Sparkles,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { api } from "../api";
import { AssetPreview, EmptyState, StatusPill } from "../components/Common";
import type { Asset, LineageEdge, LineageGraph, SearchResponse } from "../types";

interface LineagePageProps {
  token: string;
  initialAssetId?: string;
}

type ViewMode = "story" | "graph";
type DisplayMode = "assets" | "groups";
type Direction = "upstream" | "downstream";

interface PositionedNode {
  id: string;
  asset: Asset;
  x: number;
  y: number;
  depth: number;
  count: number;
  memberIds: string[];
}

interface DisplayEdge extends LineageEdge {
  displaySourceId: string;
  displayTargetId: string;
}

interface AssetGroup {
  key: string;
  title: string;
  description: string;
  assets: Asset[];
}

const SCOPE_OPTIONS = [
  { value: 1, title: "Nearby", note: "Only directly connected assets" },
  { value: 4, title: "Typical pipeline", note: "Enough for most video workflows" },
  { value: 8, title: "Extended history", note: "Explore long transformation chains" },
  { value: 16, title: "Deep audit", note: "Maximum diagnostic context" },
];

export function LineagePage({ token, initialAssetId }: LineagePageProps) {
  const [assetId, setAssetId] = useState(initialAssetId ?? "");
  const [history, setHistory] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const [suggestions, setSuggestions] = useState<Asset[]>([]);
  const [graph, setGraph] = useState<LineageGraph | null>(null);
  const [scope, setScope] = useState(4);
  const [viewMode, setViewMode] = useState<ViewMode>("story");
  const [displayMode, setDisplayMode] = useState<DisplayMode>("groups");
  const [selectedEdge, setSelectedEdge] = useState<LineageEdge | null>(null);
  const [selectedNode, setSelectedNode] = useState<PositionedNode | null>(null);
  const [scale, setScale] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (initialAssetId) setAssetId(initialAssetId);
  }, [initialAssetId]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      api<SearchResponse>("/assets/search", token, {
        method: "POST",
        body: JSON.stringify({ query: search || null, page_size: 40 }),
      })
        .then((result) => {
          setSuggestions(result.items);
          if (!assetId && result.items[0]) setAssetId(result.items[0].id);
        })
        .catch(() => undefined);
    }, 220);
    return () => window.clearTimeout(timer);
  }, [assetId, search, token]);

  useEffect(() => {
    if (!assetId) return;
    setLoading(true);
    setError("");
    api<LineageGraph>(`/assets/${assetId}/lineage?max_depth=${scope}`, token)
      .then((result) => {
        setGraph(result);
        setSelectedEdge(null);
        setSelectedNode(null);
      })
      .catch((caught) => setError(caught instanceof Error ? caught.message : "Unable to load lineage"))
      .finally(() => setLoading(false));
  }, [assetId, scope, token]);

  const layout = useMemo(() => (graph ? buildLayout(graph, displayMode) : null), [displayMode, graph]);
  const focus = graph?.nodes.find((node) => node.id === graph.focus_asset_id) ?? null;
  const directUpstream = useMemo(() => directNeighbours(graph, "upstream"), [graph]);
  const directDownstream = useMemo(() => directNeighbours(graph, "downstream"), [graph]);
  const upstreamGroups = useMemo(() => groupAssets(directUpstream, graph), [directUpstream, graph]);
  const downstreamGroups = useMemo(() => groupAssets(directDownstream, graph), [directDownstream, graph]);
  const storyStages = useMemo(() => buildStoryStages(graph), [graph]);

  const focusOn = (nextId: string) => {
    if (!nextId || nextId === assetId || nextId.startsWith("group:")) return;
    if (assetId) setHistory((items) => [...items.slice(-19), assetId]);
    setAssetId(nextId);
  };

  const goBack = () => {
    setHistory((items) => {
      const copy = [...items];
      const previous = copy.pop();
      if (previous) setAssetId(previous);
      return copy;
    });
  };

  return (
    <div className="page-stack">
      <section className="page-intro lineage-page-intro">
        <div>
          <span className="eyebrow">REPRODUCIBILITY</span>
          <h2>Understand where an asset came from and what it created</h2>
          <p>Start with one asset. Move upstream to its sources or downstream to generated outputs. The simple story view hides graph noise; the technical graph remains available for audits.</p>
        </div>
        <div className="lineage-view-switch" role="group" aria-label="Lineage view">
          <button className={viewMode === "story" ? "selected" : ""} onClick={() => setViewMode("story")}><Route size={16} />Story view</button>
          <button className={viewMode === "graph" ? "selected" : ""} onClick={() => setViewMode("graph")}><GitBranch size={16} />Technical graph</button>
        </div>
      </section>

      <section className="surface lineage-search-bar">
        <label className="search-control">
          <Search size={18} />
          <input value={search} onChange={(event: React.ChangeEvent<HTMLInputElement>) => setSearch(event.target.value)} placeholder="Search assets by filename or type" />
        </label>
        <select value={assetId} onChange={(event: React.ChangeEvent<HTMLSelectElement>) => focusOn(event.target.value)} aria-label="Selected lineage asset">
          {suggestions.map((asset) => <option value={asset.id} key={asset.id}>{asset.filename} · {assetLabel(asset, graph)}</option>)}
        </select>
        {history.length > 0 && <button className="secondary-button lineage-back-button" onClick={goBack}><ChevronLeft size={16} />Back</button>}
      </section>

      {error && <div className="alert error-alert">{error}</div>}
      {loading && <div className="surface loading-panel">Loading transformation history…</div>}
      {!loading && (!graph || !focus) ? (
        <EmptyState title="No lineage available" message="Upload and process media, then select a source or generated output here." />
      ) : graph && focus ? (
        <>
          {viewMode === "story" ? (
            <StoryView
              graph={graph}
              focus={focus}
              token={token}
              upstreamGroups={upstreamGroups}
              downstreamGroups={downstreamGroups}
              storyStages={storyStages}
              onFocus={focusOn}
            />
          ) : layout ? (
            <TechnicalGraph
              graph={graph}
              layout={layout}
              token={token}
              scope={scope}
              setScope={setScope}
              displayMode={displayMode}
              setDisplayMode={setDisplayMode}
              scale={scale}
              setScale={setScale}
              selectedEdge={selectedEdge}
              setSelectedEdge={setSelectedEdge}
              selectedNode={selectedNode}
              setSelectedNode={setSelectedNode}
              onFocus={focusOn}
            />
          ) : null}
        </>
      ) : null}
    </div>
  );
}

function StoryView({
  graph,
  focus,
  token,
  upstreamGroups,
  downstreamGroups,
  storyStages,
  onFocus,
}: {
  graph: LineageGraph;
  focus: Asset;
  token: string;
  upstreamGroups: AssetGroup[];
  downstreamGroups: AssetGroup[];
  storyStages: Array<{ key: string; title: string; description: string; count: number; assets: Asset[] }>;
  onFocus: (id: string) => void;
}) {
  return (
    <>
      <section className="surface lineage-story-navigator">
        <div className="story-lane story-upstream">
          <div className="story-lane-heading"><ArrowLeft size={18} /><div><strong>Upstream sources</strong><span>What was used to make this asset</span></div></div>
          <GroupedAssetList groups={upstreamGroups} empty="This is an original/root asset." direction="upstream" graph={graph} onFocus={onFocus} />
        </div>

        <div className="story-current-card">
          <span className="eyebrow">CURRENT ASSET</span>
          <AssetPreview asset={focus} token={token} eager />
          <div className="story-current-copy">
            <strong>{focus.filename}</strong>
            <span>{assetLabel(focus, graph)}</span>
          </div>
          <StatusPill status={focus.status} />
          <code>{focus.id}</code>
        </div>

        <div className="story-lane story-downstream">
          <div className="story-lane-heading"><ArrowRight size={18} /><div><strong>Derived outputs</strong><span>What this asset helped generate</span></div></div>
          <GroupedAssetList groups={downstreamGroups} empty="No derived output is recorded for this asset." direction="downstream" graph={graph} onFocus={onFocus} />
        </div>
      </section>

      <section className="surface processing-story-panel">
        <div className="section-heading lineage-story-heading">
          <div><span className="eyebrow">PROCESSING STORY</span><h3>How this lineage is organized</h3><p>Large frame sets are summarized by stage. Open a stage to navigate individual assets.</p></div>
          <div className="lineage-story-stats"><span><strong>{graph.nodes.length}</strong> assets loaded</span><span><strong>{graph.edges.length}</strong> transformation links</span>{graph.truncated && <span className="warning-chip">Safely truncated</span>}</div>
        </div>
        <div className="processing-stage-list">
          {storyStages.map((stage, index) => (
            <details className="processing-stage" key={stage.key} open={stage.key === "visual_summaries" || stage.key === "preview_media"}>
              <summary>
                <span className="stage-number">{index + 1}</span>
                <div><strong>{stage.title}</strong><span>{stage.description}</span></div>
                <span className="stage-count">{stage.count}</span>
                <ChevronRight size={17} />
              </summary>
              <div className="stage-assets">
                {stage.assets.slice(0, 24).map((asset) => (
                  <button key={asset.id} onClick={() => onFocus(asset.id)}>
                    <AssetKindIcon asset={asset} graph={graph} />
                    <div><strong>{assetLabel(asset, graph)}</strong><span>{asset.filename}</span></div>
                    <ArrowRight size={15} />
                  </button>
                ))}
                {stage.assets.length > 24 && <div className="stage-overflow-note">Showing 24 of {stage.assets.length} assets. Use Technical graph or search for a specific frame.</div>}
              </div>
            </details>
          ))}
          {storyStages.length === 0 && <div className="story-empty">No processing stages are connected to this asset within the selected lineage.</div>}
        </div>
      </section>

      <section className="surface visualization-explainer">
        <div className="visualization-explainer-icon"><Sparkles /></div>
        <div>
          <span className="eyebrow">DERIVED VISUALIZATIONS</span>
          <h3>These are deterministic summaries—not AI-generated images</h3>
          <p><strong>Media metadata report</strong> comes from FFprobe. <strong>Contact sheet</strong> combines up to 12 representative frames. <strong>Video timeline</strong> plots sampled timestamps across the source duration. Each output has its own UUID and transformation record.</p>
        </div>
      </section>
    </>
  );
}

function GroupedAssetList({ groups, empty, direction, graph, onFocus }: { groups: AssetGroup[]; empty: string; direction: Direction; graph: LineageGraph; onFocus: (id: string) => void }) {
  if (groups.length === 0) return <div className="story-empty">{empty}</div>;
  return (
    <div className="story-group-list">
      {groups.map((group) => (
        <div className="story-asset-group" key={group.key}>
          <div className="story-group-title"><div><strong>{group.title}</strong><span>{group.description}</span></div><b>{group.assets.length}</b></div>
          <div className="story-group-assets">
            {group.assets.slice(0, 6).map((asset) => (
              <button key={asset.id} onClick={() => onFocus(asset.id)}>
                {direction === "upstream" && <ArrowLeft size={14} />}
                <AssetKindIcon asset={asset} graph={graph} />
                <div><strong>{assetLabel(asset, graph)}</strong><span>{asset.filename}</span></div>
                {direction === "downstream" && <ArrowRight size={14} />}
              </button>
            ))}
            {group.assets.length > 6 && <span className="more-assets">+{group.assets.length - 6} more</span>}
          </div>
        </div>
      ))}
    </div>
  );
}

function TechnicalGraph({
  graph,
  layout,
  token,
  scope,
  setScope,
  displayMode,
  setDisplayMode,
  scale,
  setScale,
  selectedEdge,
  setSelectedEdge,
  selectedNode,
  setSelectedNode,
  onFocus,
}: {
  graph: LineageGraph;
  layout: ReturnType<typeof buildLayout>;
  token: string;
  scope: number;
  setScope: React.Dispatch<React.SetStateAction<number>>;
  displayMode: DisplayMode;
  setDisplayMode: React.Dispatch<React.SetStateAction<DisplayMode>>;
  scale: number;
  setScale: React.Dispatch<React.SetStateAction<number>>;
  selectedEdge: LineageEdge | null;
  setSelectedEdge: React.Dispatch<React.SetStateAction<LineageEdge | null>>;
  selectedNode: PositionedNode | null;
  setSelectedNode: React.Dispatch<React.SetStateAction<PositionedNode | null>>;
  onFocus: (id: string) => void;
}) {
  return (
    <>
      <details className="surface lineage-advanced-settings">
        <summary><Settings2 size={17} /><div><strong>Graph exploration settings</strong><span>Change query distance and grouping only when you need more diagnostic detail.</span></div><ChevronRight size={17} /></summary>
        <div className="lineage-advanced-body">
          <div className="scope-control">
            <div><strong>How far should the graph explore?</strong><span>Each step is one recorded transformation away from the current asset.</span></div>
            <div className="scope-options">
              {SCOPE_OPTIONS.map((option) => (
                <button key={option.value} className={scope === option.value ? "selected" : ""} onClick={() => setScope(option.value)}>
                  <strong>{option.title}</strong><span>{option.note}</span>
                </button>
              ))}
            </div>
          </div>
          <div className="display-control">
            <div><strong>Node detail</strong><span>Group large frame collections to keep the technical graph readable.</span></div>
            <div className="segmented-text-control">
              <button className={displayMode === "groups" ? "selected" : ""} onClick={() => setDisplayMode("groups")}><Group size={16} />Group repeated assets</button>
              <button className={displayMode === "assets" ? "selected" : ""} onClick={() => setDisplayMode("assets")}><Layers3 size={16} />Show each asset</button>
            </div>
          </div>
        </div>
      </details>

      <div className="lineage-workspace">
        <section className="surface lineage-canvas-shell">
          <div className="lineage-summary">
            <div><strong>{graph.nodes.length}</strong><span>assets loaded</span></div>
            <div><strong>{graph.edges.length}</strong><span>links loaded</span></div>
            <div><strong>{scope}</strong><span>maximum steps</span></div>
            {graph.truncated && <div className="warning-chip">Result safely truncated</div>}
            <div className="zoom-controls"><button onClick={() => setScale((value) => Math.max(.65, value - .1))} aria-label="Zoom out"><ZoomOut size={16} /></button><button onClick={() => setScale((value) => Math.min(1.5, value + .1))} aria-label="Zoom in"><ZoomIn size={16} /></button></div>
          </div>
          <div className="lineage-scroll">
            <svg className="lineage-graph" viewBox={`0 0 ${layout.width} ${layout.height}`} style={{ transform: `scale(${scale})`, transformOrigin: "top left" }} role="img" aria-label="Interactive transformation lineage graph">
              <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" /></marker></defs>
              {layout.edges.map((edge) => {
                const source = layout.byId.get(edge.displaySourceId);
                const target = layout.byId.get(edge.displayTargetId);
                if (!source || !target) return null;
                const active = selectedEdge?.transformation_id === edge.transformation_id;
                return (
                  <g key={`${edge.transformation_id}-${edge.displaySourceId}-${edge.displayTargetId}`} className={`graph-edge ${active ? "selected" : ""}`} onClick={() => { setSelectedEdge(edge); setSelectedNode(null); }}>
                    <path d={edgePath(source, target)} markerEnd="url(#arrow)" />
                    {displayMode === "assets" && <text x={(source.x + target.x) / 2 + 105} y={(source.y + target.y) / 2 - 8}>{pretty(edge.transformation_type)}</text>}
                  </g>
                );
              })}
              {layout.nodes.map((node) => {
                const isFocus = node.memberIds.includes(graph.focus_asset_id);
                return (
                  <g key={node.id} className={`graph-node ${isFocus ? "focus" : node.depth < 0 ? "ancestor" : "descendant"}`} transform={`translate(${node.x},${node.y})`} onClick={() => { setSelectedNode(node); setSelectedEdge(null); }}>
                    <rect width="220" height="92" rx="10" />
                    <circle cx="25" cy="28" r="9" />
                    <text className="node-type" x="43" y="32">{node.count > 1 ? `${pretty(node.asset.asset_type)} group` : assetLabel(node.asset, graph)}</text>
                    <text className="node-name" x="18" y="59">{truncate(node.asset.filename, 28)}</text>
                    <text className="node-meta" x="18" y="79">{node.count > 1 ? `${node.count} assets grouped` : node.asset.status}</text>
                  </g>
                );
              })}
            </svg>
          </div>
        </section>

        <aside className="surface lineage-inspector">
          {selectedEdge ? <EdgeInspector edge={selectedEdge} /> : selectedNode ? <NodeInspector node={selectedNode} token={token} graph={graph} onFocus={onFocus} /> : <div className="inspector-placeholder"><GitBranch size={32} /><h3>Select a node or arrow</h3><p>Node: inspect an asset and optionally make it the focus. Arrow: inspect the exact reproducible transformation.</p></div>}
        </aside>
      </div>
    </>
  );
}

function NodeInspector({ node, token, graph, onFocus }: { node: PositionedNode; token: string; graph: LineageGraph; onFocus: (id: string) => void }) {
  if (node.count > 1) {
    return <div className="inspector-content"><span className="eyebrow">ASSET GROUP</span><h3>{pretty(node.asset.asset_type)}</h3><div className="group-count"><Group />{node.count} assets at the same lineage level</div><p>Switch to “Show each asset” to inspect a specific member, or use Story view for a summarized list.</p></div>;
  }
  return (
    <div className="inspector-content">
      <span className="eyebrow">ASSET NODE</span>
      <h3>{node.asset.filename}</h3>
      <AssetPreview asset={node.asset} token={token} eager />
      <div className="drawer-status"><StatusPill status={node.asset.status} /><span>{assetLabel(node.asset, graph)}</span></div>
      <dl className="status-list">
        <div><dt>UUID</dt><dd><code>{node.asset.id}</code></dd></div>
        <div><dt>Media type</dt><dd>{node.asset.media_type}</dd></div>
        <div><dt>Lineage position</dt><dd>{node.depth < 0 ? `${Math.abs(node.depth)} step(s) upstream` : node.depth > 0 ? `${node.depth} step(s) downstream` : "current focus"}</dd></div>
      </dl>
      <button className="primary-button inspector-focus-button" onClick={() => onFocus(node.asset.id)}><LocateFixed size={16} />Explore from this asset</button>
    </div>
  );
}

function EdgeInspector({ edge }: { edge: LineageEdge }) {
  return (
    <div className="inspector-content">
      <span className="eyebrow">TRANSFORMATION</span>
      <h3>{transformationLabel(edge.transformation_type)}</h3>
      <p className="edge-explanation">{transformationDescription(edge.transformation_type)}</p>
      <div className="edge-version">Contract version {edge.transformation_version}</div>
      <dl className="status-list">
        <div><dt>Transformation ID</dt><dd><code>{edge.transformation_id}</code></dd></div>
        <div><dt>Code version</dt><dd><code>{edge.code_version ?? "not supplied"}</code></dd></div>
        <div><dt>Container</dt><dd><code>{edge.container_image ?? "not supplied"}</code></dd></div>
      </dl>
      <h4>Reproduction parameters</h4>
      <pre>{JSON.stringify(edge.parameters, null, 2)}</pre>
    </div>
  );
}

function AssetKindIcon({ asset, graph }: { asset: Asset; graph: LineageGraph }) {
  const label = assetLabel(asset, graph).toLowerCase();
  if (label.includes("metadata")) return <FileJson size={16} />;
  if (label.includes("contact sheet")) return <Images size={16} />;
  if (label.includes("timeline")) return <Route size={16} />;
  if (asset.media_type.startsWith("video/")) return <Film size={16} />;
  if (asset.media_type.startsWith("image/")) return <ImageIcon size={16} />;
  return <Boxes size={16} />;
}

function directNeighbours(graph: LineageGraph | null, direction: Direction): Asset[] {
  if (!graph) return [];
  const ids = new Set<string>();
  for (const edge of graph.edges) {
    if (direction === "upstream" && edge.target_asset_id === graph.focus_asset_id) ids.add(edge.source_asset_id);
    if (direction === "downstream" && edge.source_asset_id === graph.focus_asset_id) ids.add(edge.target_asset_id);
  }
  return graph.nodes.filter((node) => ids.has(node.id));
}

function groupAssets(assets: Asset[], graph: LineageGraph | null): AssetGroup[] {
  const groups = new Map<string, AssetGroup>();
  for (const asset of assets) {
    const info = assetGroupInfo(asset, graph);
    const current = groups.get(info.key);
    if (current) current.assets.push(asset);
    else groups.set(info.key, { ...info, assets: [asset] });
  }
  return [...groups.values()].sort((a, b) => groupOrder(a.key) - groupOrder(b.key) || a.title.localeCompare(b.title));
}

function buildStoryStages(graph: LineageGraph | null) {
  if (!graph) return [];
  const stageMap = new Map<string, { key: string; title: string; description: string; assets: Asset[] }>();
  for (const asset of graph.nodes) {
    if (asset.id === graph.focus_asset_id) continue;
    const info = assetGroupInfo(asset, graph);
    const existing = stageMap.get(info.key);
    if (existing) existing.assets.push(asset);
    else stageMap.set(info.key, { ...info, assets: [asset] });
  }
  return [...stageMap.values()]
    .sort((a, b) => groupOrder(a.key) - groupOrder(b.key))
    .map((stage) => ({ ...stage, count: stage.assets.length }));
}

function assetGroupInfo(asset: Asset, graph: LineageGraph | null): Omit<AssetGroup, "assets"> {
  const label = assetLabel(asset, graph);
  if (asset.asset_type === "raw_video" || asset.asset_type === "raw_image") return { key: "source_media", title: "Source media", description: "Original uploaded or registered inputs" };
  if (asset.asset_type === "processed_clip") return { key: "processed_media", title: "Processed media", description: "Browser-ready or optimized video outputs" };
  if (asset.asset_type === "extracted_frame") return { key: "frames", title: "Extracted frames", description: "Frames decoded from source video" };
  if (asset.asset_type === "crop" || asset.asset_type === "thumbnail" || asset.asset_type === "annotated_image") return { key: "preview_media", title: "Preview media", description: "Crops, thumbnails, and annotated images" };
  if (label === "Media metadata report") return { key: "reports", title: "Reports", description: "Machine-readable technical metadata" };
  if (label === "Contact sheet" || label === "Video timeline") return { key: "visual_summaries", title: "Visual summaries", description: "Human-readable overviews built from sampled frames" };
  if (asset.asset_type === "derived_visualization") return { key: "visual_summaries", title: "Visual summaries", description: "Generated summaries and diagnostic views" };
  return { key: "other", title: "Other derived assets", description: "Additional registered pipeline outputs" };
}

function groupOrder(key: string): number {
  return ({ source_media: 0, processed_media: 1, frames: 2, preview_media: 3, visual_summaries: 4, reports: 5, other: 6 } as Record<string, number>)[key] ?? 99;
}

function assetLabel(asset: Asset, graph: LineageGraph | null): string {
  const metadata = asset.metadata ?? {};
  if (asset.asset_type === "derived_visualization") {
    if (metadata.report_type === "ffprobe") return "Media metadata report";
    if (metadata.visualization_type === "media_timeline") return "Video timeline";
    const incoming = graph?.edges.find((edge) => edge.target_asset_id === asset.id);
    if (incoming?.transformation_type === "compose_contact_sheet") return "Contact sheet";
    if (incoming?.transformation_type === "render_timeline") return "Video timeline";
    if (incoming?.transformation_type === "extract_metadata") return "Media metadata report";
    if (asset.filename.includes("contact-sheet")) return "Contact sheet";
    if (asset.filename.includes("timeline")) return "Video timeline";
    if (asset.media_type === "application/json") return "Metadata report";
    return "Derived visualization";
  }
  return pretty(asset.asset_type);
}

function transformationLabel(value: string): string {
  return ({
    extract_metadata: "Extract media metadata",
    extract_frames: "Extract video frames",
    compose_contact_sheet: "Compose contact sheet",
    render_timeline: "Render video timeline",
    resize: "Resize image",
    crop: "Crop image",
    annotate: "Annotate image",
    transcode: "Transcode video",
  } as Record<string, string>)[value] ?? pretty(value);
}

function transformationDescription(value: string): string {
  return ({
    extract_metadata: "FFprobe reads technical media properties and stores them as a JSON report.",
    extract_frames: "FFmpeg decodes frames according to the selected extraction policy.",
    compose_contact_sheet: "Pillow resizes and arranges representative frames into a labeled grid.",
    render_timeline: "Pillow plots representative frame timestamps across the full video duration.",
    resize: "A source image is resized using the recorded dimensions and algorithm.",
    crop: "A rectangular region is cut from the source image.",
    annotate: "Recorded labels or overlays are drawn onto the source image.",
    transcode: "FFmpeg creates a browser-compatible or optimized video copy.",
  } as Record<string, string>)[value] ?? "This edge records the exact operation that produced the downstream asset.";
}

function buildLayout(graph: LineageGraph, mode: DisplayMode) {
  const depths = calculateDepths(graph);
  const rawNodes = graph.nodes.map((asset) => ({ asset, depth: depths.get(asset.id) ?? 0 }));
  const groups = new Map<string, { asset: Asset; depth: number; members: Asset[] }>();
  for (const item of rawNodes) {
    const key = mode === "groups" && item.asset.id !== graph.focus_asset_id
      ? `group:${item.depth}:${assetGroupInfo(item.asset, graph).key}`
      : item.asset.id;
    const existing = groups.get(key);
    if (existing) existing.members.push(item.asset);
    else groups.set(key, { asset: item.asset, depth: item.depth, members: [item.asset] });
  }

  const grouped = [...groups.entries()];
  const minDepth = Math.min(...grouped.map(([, item]) => item.depth), 0);
  const columns = new Map<number, Array<[string, { asset: Asset; depth: number; members: Asset[] }]>>();
  for (const item of grouped) {
    const column = columns.get(item[1].depth) ?? [];
    column.push(item);
    columns.set(item[1].depth, column);
  }

  const nodes: PositionedNode[] = [];
  for (const [depth, column] of [...columns.entries()].sort(([a], [b]) => a - b)) {
    column.sort((a, b) => assetGroupInfo(a[1].asset, graph).key.localeCompare(assetGroupInfo(b[1].asset, graph).key) || a[1].asset.filename.localeCompare(b[1].asset.filename));
    column.forEach(([id, item], index) => {
      nodes.push({
        id,
        asset: item.asset,
        depth,
        count: item.members.length,
        memberIds: item.members.map((member) => member.id),
        x: 35 + (depth - minDepth) * 300,
        y: 45 + index * 125,
      });
    });
  }

  const groupForAsset = new Map<string, string>();
  for (const node of nodes) for (const memberId of node.memberIds) groupForAsset.set(memberId, node.id);
  const edgeMap = new Map<string, DisplayEdge>();
  for (const edge of graph.edges) {
    const displaySourceId = groupForAsset.get(edge.source_asset_id);
    const displayTargetId = groupForAsset.get(edge.target_asset_id);
    if (!displaySourceId || !displayTargetId || displaySourceId === displayTargetId) continue;
    const key = `${displaySourceId}->${displayTargetId}`;
    if (!edgeMap.has(key)) edgeMap.set(key, { ...edge, displaySourceId, displayTargetId });
  }

  const byId = new Map(nodes.map((node) => [node.id, node]));
  const maxColumnLength = Math.max(...[...columns.values()].map((items) => items.length), 1);
  return {
    nodes,
    edges: [...edgeMap.values()],
    byId,
    width: Math.max(820, (Math.max(...grouped.map(([, item]) => item.depth), 0) - minDepth + 1) * 300 + 60),
    height: Math.max(430, maxColumnLength * 125 + 90),
  };
}

function calculateDepths(graph: LineageGraph): Map<string, number> {
  const depths = new Map<string, number>([[graph.focus_asset_id, 0]]);
  for (let pass = 0; pass < graph.nodes.length + 2; pass += 1) {
    let changed = false;
    for (const edge of graph.edges) {
      const source = depths.get(edge.source_asset_id);
      const target = depths.get(edge.target_asset_id);
      if (target !== undefined && source === undefined) {
        depths.set(edge.source_asset_id, target - 1);
        changed = true;
      }
      if (source !== undefined && target === undefined) {
        depths.set(edge.target_asset_id, source + 1);
        changed = true;
      }
    }
    if (!changed) break;
  }
  return depths;
}

function edgePath(source: PositionedNode, target: PositionedNode): string {
  const startX = source.x + 220;
  const startY = source.y + 46;
  const endX = target.x;
  const endY = target.y + 46;
  const bend = Math.max(45, Math.abs(endX - startX) * .45);
  return `M ${startX} ${startY} C ${startX + bend} ${startY}, ${endX - bend} ${endY}, ${endX} ${endY}`;
}

function pretty(value: string): string {
  return value.replaceAll("_", " ");
}

function truncate(value: string, length: number): string {
  return value.length > length ? `${value.slice(0, length - 1)}…` : value;
}
