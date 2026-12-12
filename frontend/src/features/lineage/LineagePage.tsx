import { useEffect, useState } from "react";
import { ChevronLeft, ExternalLink, GitBranch, ListTree, Network, Route } from "lucide-react";
import type { PageProps } from "@/entities";
import { isAssetId, type Asset } from "@/entities";
import { formatBytes, humanize, relativeTime } from "@/shared/lib/format";
import { useAsync } from "@/shared/lib/useAsync";
import { Alert, Button, Card, EmptyState, Identifier, PageHeader, Segmented, SkeletonRows, StatusBadge } from "@/shared/ui";
import { AssetPicker } from "@/entities/asset/AssetPicker";
import { AssetPreview } from "@/entities/asset/AssetPreview";
import { assetsApi } from "@/entities/asset/api";
import { lineageApi } from "./api";
import { LineageGraphView } from "./LineageGraphView";
import { LineageTree } from "./LineageTree";
import { FocusSummary, LineageStory } from "./LineageStory";
import type { ViewMode } from "./model";

export function LineagePage({ token, routeId, navigate }: PageProps) {
  const assetId = isAssetId(routeId) ? routeId : undefined;
  const [view, setView] = useState<ViewMode>("story");
  const [depth, setDepth] = useState(4);
  const [history, setHistory] = useState<string[]>([]);

  const graph = useAsync(async () => (assetId ? lineageApi.graph(token, assetId, depth) : null), [token, assetId, depth]);
  const recent = useAsync(async () => (assetId ? null : (await assetsApi.search(token, { page_size: 8 })).items), [token, assetId]);

  useEffect(() => {
    if (assetId) window.scrollTo({ top: 0, behavior: "smooth" });
  }, [assetId]);

  const focusOn = (id: string) => {
    if (!id || id === assetId || id.startsWith("group:")) return;
    if (assetId) setHistory((items) => [...items.slice(-29), assetId]);
    navigate({ page: "lineage", id });
  };

  const back = () => {
    const previous = history[history.length - 1];
    setHistory((items) => items.slice(0, -1));
    if (previous) navigate({ page: "lineage", id: previous });
  };

  const data = graph.data;
  const focus = data?.nodes.find((node) => node.id === data.focus_asset_id) ?? null;

  return (
    <>
      <PageHeader
        title="Lineage"
        description="See what an asset was made from and everything produced from it."
        info="Every processing step records a link from its input to its output. Follow links upstream to the original upload or downstream to every derived file, in any number of steps."
        actions={
          assetId && (
            <Segmented
              label="View"
              value={view}
              onChange={setView}
              options={[
                { value: "story", label: "Story", icon: Route },
                { value: "tree", label: "Tree", icon: ListTree },
                { value: "graph", label: "Graph", icon: Network },
              ]}
            />
          )
        }
      />

      <div className="card toolbar">
        {history.length > 0 && <Button icon={ChevronLeft} onClick={back}>Back</Button>}
        <div style={{ flex: 1, minWidth: 220 }}>
          <AssetPicker token={token} onSelect={(asset) => focusOn(asset.id)} placeholder={assetId ? "Explore another asset…" : "Find an asset to explore…"} />
        </div>
      </div>

      {!assetId ? (
        <Card title="Recent assets" icon={GitBranch} subtitle="Pick one to see its lineage">
          {recent.loading ? (
            <SkeletonRows rows={4} height={56} />
          ) : !recent.data?.length ? (
            <EmptyState icon={GitBranch} title="No assets yet" action={<Button variant="primary" onClick={() => navigate({ page: "upload" })}>Upload media</Button>}>
              Upload and process a video to build your first lineage.
            </EmptyState>
          ) : (
            <div className="recent-grid">
              {recent.data.map((asset: Asset) => (
                <button type="button" key={asset.id} className="asset-row asset-row--card" onClick={() => focusOn(asset.id)}>
                  <span className="asset-row__thumb"><AssetPreview asset={asset} token={token} /></span>
                  <span className="asset-row__name">
                    <span className="truncate" style={{ fontWeight: 560 }}>{asset.filename}</span>
                    <span className="muted text-sm truncate">{humanize(asset.asset_type)} · {formatBytes(asset.size_bytes)} · {relativeTime(asset.created_at)}</span>
                  </span>
                  <StatusBadge status={asset.status} />
                </button>
              ))}
            </div>
          )}
        </Card>
      ) : graph.loading ? (
        <Card><SkeletonRows rows={5} height={56} /></Card>
      ) : graph.error || !data || !focus ? (
        <Alert tone="danger" title="Lineage unavailable" action={<Button size="sm" onClick={() => void graph.reload()}>Try again</Button>}>
          {graph.error ?? "This asset was not found in your workspace."}
        </Alert>
      ) : (
        <>
          <FocusSummary
            graph={data}
            focus={focus}
            preview={<AssetPreview asset={focus} token={token} eager />}
            actions={
              <div className="row">
                <Identifier value={focus.id} short />
                <Button size="sm" icon={ExternalLink} onClick={() => navigate({ page: "assets", id: focus.id })}>Asset details</Button>
              </div>
            }
          />
          {graph.refreshing && <div className="progress progress--sm progress--indeterminate"><div className="progress__track"><div className="progress__bar" /></div></div>}
          {view === "story" ? (
            <LineageStory graph={data} onFocus={focusOn} />
          ) : view === "tree" ? (
            <LineageTree key={data.focus_asset_id} graph={data} onFocus={focusOn} />
          ) : (
            <LineageGraphView graph={data} token={token} depth={depth} onDepthChange={setDepth} onFocus={focusOn} />
          )}
        </>
      )}
    </>
  );
}
