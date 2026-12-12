/** Technical graph: pannable, zoomable SVG with an inspector for nodes and links. */
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { GitBranch, Group, Layers3, LocateFixed, Maximize2, ZoomIn, ZoomOut } from "lucide-react";
import type { LineageEdge, LineageGraph } from "@/entities";
import { formatNumber, humanize, pretty, truncate } from "@/shared/lib/format";
import { Alert, Button, Card, EmptyState, IconButton, Identifier, KeyValue, Segmented, Select, StatusBadge } from "@/shared/ui";
import { AssetPreview } from "@/entities/asset/AssetPreview";
import { assetLabel, buildLayout, edgePath, transformationDescription, transformationLabel, type DisplayMode, type PositionedNode } from "./model";

export const DEPTH_OPTIONS = [
  { value: "1", label: "1 step (direct links)" },
  { value: "4", label: "4 steps (typical pipeline)" },
  { value: "8", label: "8 steps (long chains)" },
  { value: "16", label: "16 steps (deepest view)" },
];

const NODE_W = 220;
const NODE_H = 92;
const MIN_ZOOM = 0.4;
const MAX_ZOOM = 1.8;

function positionLabel(depth: number): string {
  if (depth === 0) return "Current asset";
  return depth < 0 ? `${Math.abs(depth)} step${depth === -1 ? "" : "s"} upstream` : `${depth} step${depth === 1 ? "" : "s"} downstream`;
}

export function LineageGraphView({
  graph,
  token,
  depth,
  onDepthChange,
  onFocus,
}: {
  graph: LineageGraph;
  token: string;
  depth: number;
  onDepthChange: (depth: number) => void;
  onFocus: (id: string) => void;
}) {
  const [mode, setMode] = useState<DisplayMode>("groups");
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [selection, setSelection] = useState<{ kind: "node"; node: PositionedNode } | { kind: "edge"; edge: LineageEdge } | null>(null);
  const layout = useMemo(() => buildLayout(graph, mode), [graph, mode]);
  const viewportRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; y: number; panX: number; panY: number; moved: boolean } | null>(null);

  const fit = () => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    // fit the real node bounds, not the padded canvas
    const right = Math.max(...layout.nodes.map((node) => node.x + NODE_W)) + 30;
    const bottom = Math.max(...layout.nodes.map((node) => node.y + NODE_H)) + 30;
    const left = Math.min(...layout.nodes.map((node) => node.x)) - 30;
    const top = Math.min(...layout.nodes.map((node) => node.y)) - 30;
    const width = right - left;
    const height = bottom - top;
    const scale = Math.max(MIN_ZOOM, Math.min(1.1, viewport.clientWidth / width, viewport.clientHeight / height));
    setZoom(+scale.toFixed(2));
    setPan({ x: (viewport.clientWidth - width * scale) / 2 - left * scale, y: Math.max(0, (viewport.clientHeight - height * scale) / 2) - top * scale });
  };

  // Fit on new data; the focus stays in view.
  useEffect(fit, [layout]);
  useEffect(() => setSelection(null), [graph]);

  const zoomBy = (factor: number) => setZoom((value) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, +(value * factor).toFixed(2))));

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    drag.current = { x: event.clientX, y: event.clientY, panX: pan.x, panY: pan.y, moved: false };
  };
  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const state = drag.current;
    if (!state) return;
    const dx = event.clientX - state.x;
    const dy = event.clientY - state.y;
    if (!state.moved && Math.hypot(dx, dy) < 4) return;
    if (!state.moved) event.currentTarget.setPointerCapture(event.pointerId);
    state.moved = true;
    setPan({ x: state.panX + dx, y: state.panY + dy });
  };
  const onPointerUp = () => {
    window.setTimeout(() => (drag.current = null), 0);
  };
  const wasDrag = () => Boolean(drag.current?.moved);

  const onCanvasKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = 40;
    if (event.key === "+" || event.key === "=") zoomBy(1.15);
    else if (event.key === "-") zoomBy(1 / 1.15);
    else if (event.key === "0") fit();
    else if (event.key === "ArrowLeft") setPan((p) => ({ ...p, x: p.x + step }));
    else if (event.key === "ArrowRight") setPan((p) => ({ ...p, x: p.x - step }));
    else if (event.key === "ArrowUp") setPan((p) => ({ ...p, y: p.y + step }));
    else if (event.key === "ArrowDown") setPan((p) => ({ ...p, y: p.y - step }));
    else return;
    event.preventDefault();
  };

  return (
    <div className="graph-layout">
      <Card flush className="graph-card">
        <div className="graph-toolbar">
          <Select size="sm" aria-label="How far to explore" value={String(depth)} onChange={(next) => onDepthChange(Number(next))} options={DEPTH_OPTIONS} />
          <Segmented
            label="Node detail"
            value={mode}
            onChange={setMode}
            options={[
              { value: "groups", label: "Grouped", icon: Group, title: "Combine repeated assets (e.g. hundreds of frames) into one node" },
              { value: "assets", label: "Every asset", icon: Layers3, title: "Show each asset as its own node" },
            ]}
          />
          <span style={{ flex: 1 }} />
          <span className="row" style={{ gap: 2 }}>
            <IconButton icon={ZoomOut} label="Zoom out" size="sm" onClick={() => zoomBy(1 / 1.15)} disabled={zoom <= MIN_ZOOM} />
            <span className="zoom-value num" aria-live="polite">{Math.round(zoom * 100)}%</span>
            <IconButton icon={ZoomIn} label="Zoom in" size="sm" onClick={() => zoomBy(1.15)} disabled={zoom >= MAX_ZOOM} />
            <IconButton icon={Maximize2} label="Fit to screen" size="sm" onClick={fit} />
          </span>
        </div>
        {graph.truncated && (
          <div style={{ padding: "0 12px 12px" }}>
            <Alert tone="warning">This lineage is large, so only part of it is shown. Use a smaller depth, or explore from a nearer asset.</Alert>
          </div>
        )}
        <div
          ref={viewportRef}
          className="graph-viewport"
          tabIndex={0}
          role="application"
          aria-label="Lineage graph. Drag or use arrow keys to move, plus and minus to zoom, 0 to fit."
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerUp}
          onKeyDown={onCanvasKey}
          onWheel={(event) => {
            if (!event.ctrlKey && !event.metaKey) return;
            event.preventDefault();
            zoomBy(event.deltaY < 0 ? 1.1 : 1 / 1.1);
          }}
        >
          <svg className="graph" width={layout.width} height={layout.height} style={{ transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})` }} aria-hidden="false">
            <defs>
              <marker id="graph-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" className="graph-arrow" />
              </marker>
            </defs>
            {layout.edges.map((edge) => {
              const source = layout.byId.get(edge.displaySourceId);
              const target = layout.byId.get(edge.displayTargetId);
              if (!source || !target) return null;
              const active = selection?.kind === "edge" && selection.edge.transformation_id === edge.transformation_id;
              return (
                <g
                  key={`${edge.transformation_id}-${edge.displaySourceId}-${edge.displayTargetId}`}
                  className="graph-edge"
                  data-active={active}
                  onClick={() => !wasDrag() && setSelection({ kind: "edge", edge })}
                >
                  <path d={edgePath(source, target)} className="graph-edge__hit" />
                  <path d={edgePath(source, target)} className="graph-edge__line" markerEnd="url(#graph-arrow)" />
                  {mode === "assets" && (
                    <text className="graph-edge__label" x={(source.x + NODE_W + target.x) / 2} y={(source.y + target.y) / 2 + NODE_H / 2 - 8} textAnchor="middle">
                      {pretty(edge.transformation_type)}
                    </text>
                  )}
                </g>
              );
            })}
            {layout.nodes.map((node) => {
              const isFocus = node.memberIds.includes(graph.focus_asset_id);
              const kind = isFocus ? "focus" : node.depth < 0 ? "ancestor" : "descendant";
              const active = selection?.kind === "node" && selection.node.id === node.id;
              const title = node.count > 1 ? `${humanize(node.asset.asset_type)} ×${node.count}` : assetLabel(node.asset, graph);
              return (
                <g
                  key={node.id}
                  className="graph-node"
                  data-kind={kind}
                  data-active={active}
                  transform={`translate(${node.x},${node.y})`}
                  tabIndex={0}
                  role="button"
                  aria-label={`${title}, ${node.asset.filename}, ${positionLabel(node.depth)}`}
                  onClick={() => !wasDrag() && setSelection({ kind: "node", node })}
                  onDoubleClick={() => node.count === 1 && onFocus(node.asset.id)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      event.stopPropagation();
                      setSelection({ kind: "node", node });
                    }
                  }}
                >
                  <rect width={NODE_W} height={NODE_H} rx="10" className="graph-node__box" />
                  {node.count > 1 && <rect x="6" y="-6" width={NODE_W} height={NODE_H} rx="10" className="graph-node__stack" />}
                  <text className="graph-node__kind" x="16" y="24">{positionLabel(node.depth).toUpperCase()}</text>
                  <text className="graph-node__title" x="16" y="50">{truncate(title, 26)}</text>
                  <text className="graph-node__meta" x="16" y="74">{node.count > 1 ? `${formatNumber(node.count)} assets grouped` : truncate(node.asset.filename, 30)}</text>
                </g>
              );
            })}
          </svg>
        </div>
        <div className="graph-legend">
          <span><i data-kind="ancestor" />Upstream (dashed)</span>
          <span><i data-kind="focus" />Current asset (bold)</span>
          <span><i data-kind="descendant" />Downstream (solid)</span>
          <span className="muted">Click to inspect · double-click to explore from a node</span>
        </div>
      </Card>

      <Card className="graph-inspector" title={selection?.kind === "edge" ? "Transformation" : selection ? "Asset" : "Inspector"}>
        {!selection ? (
          <EmptyState icon={GitBranch} title="Select a node or arrow">A node shows an asset; an arrow shows exactly how one asset was made from another.</EmptyState>
        ) : selection.kind === "edge" ? (
          <EdgeDetails edge={selection.edge} />
        ) : (
          <NodeDetails node={selection.node} graph={graph} token={token} onFocus={onFocus} />
        )}
      </Card>
    </div>
  );
}

function NodeDetails({ node, graph, token, onFocus }: { node: PositionedNode; graph: LineageGraph; token: string; onFocus: (id: string) => void }) {
  if (node.count > 1) {
    return (
      <div className="stack">
        <h3 className="section-title">{humanize(node.asset.asset_type)} · {formatNumber(node.count)} assets</h3>
        <p className="muted">These assets sit at the same position ({positionLabel(node.depth).toLowerCase()}). Switch to “Every asset” to inspect one, or pick it from the stage list in the story view.</p>
      </div>
    );
  }
  const isFocus = node.asset.id === graph.focus_asset_id;
  return (
    <div className="stack">
      <div className="inspector-preview"><AssetPreview asset={node.asset} token={token} eager /></div>
      <div>
        <h3 className="section-title" style={{ overflowWrap: "anywhere" }}>{node.asset.filename}</h3>
        <div className="row text-sm" style={{ marginTop: 6 }}><StatusBadge status={node.asset.status} /><span>{assetLabel(node.asset, graph)}</span></div>
      </div>
      <KeyValue
        items={[
          { label: "Position", value: positionLabel(node.depth) },
          { label: "Asset ID", value: <Identifier value={node.asset.id} short /> },
          { label: "Media type", value: node.asset.media_type },
        ]}
      />
      {!isFocus && <Button variant="primary" icon={LocateFixed} block onClick={() => onFocus(node.asset.id)}>Explore from this asset</Button>}
    </div>
  );
}

function EdgeDetails({ edge }: { edge: LineageEdge }) {
  const params = Object.entries(edge.parameters ?? {});
  return (
    <div className="stack">
      <div>
        <h3 className="section-title">{transformationLabel(edge.transformation_type)}</h3>
        <p className="muted text-sm" style={{ marginTop: 4 }}>{transformationDescription(edge.transformation_type)}</p>
      </div>
      <KeyValue
        items={[
          { label: "Transformation ID", value: <Identifier value={edge.transformation_id} short /> },
          { label: "Version", value: edge.transformation_version },
          { label: "Code version", value: edge.code_version ?? <span className="muted">Not recorded</span>, info: "The exact processing code that ran, so the output can be reproduced." },
          { label: "Container image", value: edge.container_image ? <Identifier value={edge.container_image} short /> : <span className="muted">Not recorded</span> },
        ]}
      />
      <div>
        <div className="section-title" style={{ marginBottom: 6 }}>Parameters</div>
        {params.length ? (
          <KeyValue items={params.map(([key, value]) => ({ label: key, value: typeof value === "object" ? <code>{JSON.stringify(value)}</code> : String(value) }))} />
        ) : (
          <p className="muted">No parameters.</p>
        )}
      </div>
    </div>
  );
}
