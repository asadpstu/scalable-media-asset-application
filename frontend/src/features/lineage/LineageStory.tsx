/** Story view: sources ← focus → outputs, then outputs grouped by processing stage. */
import type { ReactNode } from "react";
import { ArrowLeft, ArrowRight, Boxes, ChevronDown, FileJson, Film, Image as ImageIcon, Images, Route } from "lucide-react";
import type { Asset, LineageGraph } from "@/entities";
import { formatNumber } from "@/shared/lib/format";
import { Card, EmptyState, InfoTip, StatusBadge } from "@/shared/ui";
import { assetLabel, buildStoryStages, directNeighbours, groupAssets, type AssetGroup, type Direction } from "./model";

const PREVIEW_LIMIT = 6;
const STAGE_LIMIT = 24;

export function AssetKindIcon({ asset, graph }: { asset: Asset; graph: LineageGraph }) {
  const label = assetLabel(asset, graph).toLowerCase();
  if (label.includes("metadata")) return <FileJson size={16} aria-hidden />;
  if (label.includes("contact sheet")) return <Images size={16} aria-hidden />;
  if (label.includes("timeline")) return <Route size={16} aria-hidden />;
  if (asset.media_type.startsWith("video/")) return <Film size={16} aria-hidden />;
  if (asset.media_type.startsWith("image/")) return <ImageIcon size={16} aria-hidden />;
  return <Boxes size={16} aria-hidden />;
}

function AssetLink({ asset, graph, direction, onFocus }: { asset: Asset; graph: LineageGraph; direction?: Direction; onFocus: (id: string) => void }) {
  return (
    <button type="button" className="asset-link" onClick={() => onFocus(asset.id)} title={`Explore from ${asset.filename}`}>
      {direction === "upstream" && <ArrowLeft size={14} aria-hidden className="muted" />}
      <span className="asset-link__icon"><AssetKindIcon asset={asset} graph={graph} /></span>
      <span className="asset-link__text">
        <strong className="truncate">{assetLabel(asset, graph)}</strong>
        <span className="muted text-sm truncate">{asset.filename}</span>
      </span>
      {direction !== "upstream" && <ArrowRight size={14} aria-hidden className="muted" />}
    </button>
  );
}

function Lane({ title, info, icon: Icon, groups, empty, direction, graph, onFocus }: {
  title: string;
  info: string;
  icon: typeof ArrowLeft;
  groups: AssetGroup[];
  empty: string;
  direction: Direction;
  graph: LineageGraph;
  onFocus: (id: string) => void;
}) {
  const count = groups.reduce((sum, group) => sum + group.assets.length, 0);
  return (
    <Card title={title} icon={Icon} info={info} subtitle={count ? `${formatNumber(count)} directly connected` : undefined}>
      {!groups.length ? (
        <p className="muted">{empty}</p>
      ) : (
        <div className="stack">
          {groups.map((group) => (
            <div key={group.key} className="lane-group">
              <div className="row row--between">
                <span className="section-title">{group.title}</span>
                <span className="badge badge--plain num">{formatNumber(group.assets.length)}</span>
              </div>
              {group.assets.slice(0, PREVIEW_LIMIT).map((asset) => <AssetLink key={asset.id} asset={asset} graph={graph} direction={direction} onFocus={onFocus} />)}
              {group.assets.length > PREVIEW_LIMIT && <p className="muted text-sm">+{formatNumber(group.assets.length - PREVIEW_LIMIT)} more in this group. Use the graph view or the stage list below to reach them.</p>}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

export function LineageStory({ graph, onFocus }: { graph: LineageGraph; onFocus: (id: string) => void }) {
  const upstream = groupAssets(directNeighbours(graph, "upstream"), graph);
  const downstream = groupAssets(directNeighbours(graph, "downstream"), graph);
  const stages = buildStoryStages(graph);

  return (
    <>
      <div className="grid-2">
        <Lane title="Made from" icon={ArrowLeft} info="Assets this one was produced from (one step upstream)." groups={upstream} empty="Nothing. This is an original upload." direction="upstream" graph={graph} onFocus={onFocus} />
        <Lane title="Used to make" icon={ArrowRight} info="Assets produced from this one (one step downstream)." groups={downstream} empty="Nothing has been produced from this asset yet." direction="downstream" graph={graph} onFocus={onFocus} />
      </div>

      <Card title="Everything in this lineage, by stage" icon={Route} info="All connected assets within the selected depth, grouped by the processing stage that produced them. Open a stage to move to any asset in it.">
        {!stages.length ? (
          <EmptyState icon={Route} title="No connected assets">Nothing is linked to this asset within the selected depth.</EmptyState>
        ) : (
          <div className="accordion">
            {stages.map((stage, index) => (
              <details key={stage.key} className="accordion__item" open={index === 0 && stages.length <= 3}>
                <summary>
                  <span className="stage__index num" aria-hidden>{index + 1}</span>
                  <span className="accordion__title">
                    <strong>{stage.title}</strong>
                    <span className="muted text-sm">{stage.description}</span>
                  </span>
                  <span className="badge badge--plain num">{formatNumber(stage.count)}</span>
                  <ChevronDown size={17} aria-hidden className="accordion__chevron" />
                </summary>
                <div className="accordion__body">
                  {stage.assets.slice(0, STAGE_LIMIT).map((asset) => <AssetLink key={asset.id} asset={asset} graph={graph} onFocus={onFocus} />)}
                  {stage.assets.length > STAGE_LIMIT && (
                    <p className="muted text-sm">
                      Showing {STAGE_LIMIT} of {formatNumber(stage.assets.length)}. Search for a specific file with the picker above.
                    </p>
                  )}
                </div>
              </details>
            ))}
          </div>
        )}
      </Card>
    </>
  );
}

export function FocusSummary({ graph, focus, preview, actions }: { graph: LineageGraph; focus: Asset; preview: ReactNode; actions: ReactNode }) {
  const upstream = directNeighbours(graph, "upstream").length;
  const downstream = directNeighbours(graph, "downstream").length;
  return (
    <div className="card focus-card">
      <div className="focus-card__preview">{preview}</div>
      <div className="focus-card__body">
        <div className="muted text-sm">Exploring from</div>
        <h2 className="focus-card__title truncate" title={focus.filename}>{focus.filename}</h2>
        <div className="row text-sm">
          <StatusBadge status={focus.status} />
          <span>{assetLabel(focus, graph)}</span>
        </div>
        <div className="focus-card__facts num">
          <span><strong>{formatNumber(upstream)}</strong> direct {upstream === 1 ? "source" : "sources"}</span>
          <span><strong>{formatNumber(downstream)}</strong> direct {downstream === 1 ? "output" : "outputs"}</span>
          <span>
            <strong>{formatNumber(graph.nodes.length)}</strong> assets · <strong>{formatNumber(graph.edges.length)}</strong> links loaded
            <InfoTip>Within {graph.max_depth} step(s) in each direction. Increase the depth in the graph view to load more.</InfoTip>
          </span>
        </div>
        {actions}
      </div>
    </div>
  );
}
