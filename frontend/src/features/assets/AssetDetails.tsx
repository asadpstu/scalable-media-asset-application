/** Asset details drawer: preview, facts, editable metadata and actions. */
import { useEffect, useState } from "react";
import { Download, FileJson, GitBranch, Globe2, Info, Lock, Pencil, Play, Settings2, ShieldCheck, Trash2 } from "lucide-react";
import type { Asset, AssetVisibility } from "@/entities";
import { ApiError, errorMessage } from "@/shared/api/client";
import { formatBytes, formatDateTime, humanize, relativeTime } from "@/shared/lib/format";
import { Alert, Badge, Button, ConfirmDialog, Drawer, Identifier, KeyValue, Select, StatusBadge, Tabs, useToast, type SelectOption } from "@/shared/ui";
import { MetadataEditor, metadataErrors, metadataToRows, nestedMetadata, rowsToMetadata, type MetadataRow } from "@/entities/asset/MetadataEditor";
import { DEFAULT_PROCESSING, intervalError, ProcessingOptions, type ProcessingSettings } from "@/entities/pipeline/ProcessingOptions";
import { assetsApi, downloadAsset } from "@/entities/asset/api";
import { AssetPreview } from "@/entities/asset/AssetPreview";

type Tab = "details" | "metadata" | "process";

const VISIBILITY_OPTIONS: SelectOption[] = [
  { value: "private", label: "Private", description: "Only your workspace", icon: Lock },
  { value: "restricted", label: "Restricted", description: "Your workspace; every read is audited", icon: ShieldCheck },
  { value: "public", label: "Public", description: "Anyone with the link, via CDN", icon: Globe2 },
];

export function AssetDetails({
  asset,
  token,
  onClose,
  onChanged,
  onOpenLineage,
  onOpenPipeline,
  onFilter,
}: {
  asset: Asset;
  token: string;
  onClose: () => void;
  onChanged: (asset: Asset | null) => void;
  onOpenLineage: (id: string) => void;
  onOpenPipeline: (id: string) => void;
  onFilter: (key: string, value: unknown) => void;
}) {
  const toast = useToast();
  const [tab, setTab] = useState<Tab>("details");
  const [settings, setSettings] = useState<ProcessingSettings>(DEFAULT_PROCESSING);
  const [busy, setBusy] = useState<"download" | "process" | "save" | "visibility" | null>(null);
  const [editing, setEditing] = useState(false);
  const [rows, setRows] = useState<MetadataRow[]>([]);
  const [metadataError, setMetadataError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    setTab("details");
    setEditing(false);
    setRows(metadataToRows(asset.metadata ?? {}));
    setMetadataError(null);
  }, [asset.id, asset.metadata]);

  const processable = asset.media_type.startsWith("video/") || asset.media_type.startsWith("image/");
  const available = asset.status === "available";

  const download = async () => {
    setBusy("download");
    try {
      await downloadAsset(asset.id, asset.filename, token);
    } catch (caught) {
      toast.show({ tone: "danger", title: "Download failed", description: errorMessage(caught, "Try again in a moment.") });
    } finally {
      setBusy(null);
    }
  };

  const reprocess = async () => {
    setBusy("process");
    try {
      const execution = await assetsApi.reprocess(token, asset.id, {
        name: `Reprocess ${asset.filename}`,
        pipeline_type: "standard_media_ingestion",
        processed_clip_mode: settings.clipMode,
        frame_extraction_mode: settings.frameMode,
        frame_interval_seconds: settings.frameMode === "custom_interval" ? settings.frameInterval : null,
      });
      toast.show({ tone: "info", title: "Processing started", description: asset.filename, action: { label: "Watch progress", onClick: () => onOpenPipeline(execution.id) } });
    } catch (caught) {
      toast.show({ tone: "danger", title: "Could not start processing", description: errorMessage(caught, "Try again in a moment.") });
    } finally {
      setBusy(null);
    }
  };

  /** Someone else saved first (412): show their version instead of overwriting it. */
  const reloadIfStale = async (caught: unknown) => {
    if (!(caught instanceof ApiError) || caught.status !== 412) return false;
    onChanged(await assetsApi.get(token, asset.id));
    setEditing(false);
    toast.show({ tone: "warning", title: "This asset changed meanwhile", description: "Showing the latest version. Apply your change again if it is still needed." });
    return true;
  };

  const saveMetadata = async () => {
    if (Object.keys(metadataErrors(rows)).length) return;
    setBusy("save");
    try {
      const updated = await assetsApi.update(token, asset, { ...nestedMetadata(asset.metadata ?? {}), ...rowsToMetadata(rows) });
      onChanged(updated);
      setEditing(false);
      toast.show({ tone: "success", title: "Metadata saved", description: "Search results update within a few seconds." });
    } catch (caught) {
      if (await reloadIfStale(caught)) return;
      setMetadataError(errorMessage(caught, "Unable to save metadata"));
    } finally {
      setBusy(null);
    }
  };

  const changeVisibility = async (visibility: AssetVisibility) => {
    setBusy("visibility");
    try {
      onChanged(await assetsApi.setVisibility(token, asset, visibility));
      toast.show({ tone: "success", title: "Access updated", description: VISIBILITY_OPTIONS.find((option) => option.value === visibility)?.description });
    } catch (caught) {
      if (await reloadIfStale(caught)) return;
      toast.show({ tone: "danger", title: "Could not change access", description: errorMessage(caught, "Try again in a moment.") });
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    try {
      await assetsApi.remove(token, asset.id);
      toast.show({ tone: "success", title: "Asset deleted", description: `${asset.filename} was removed. Its lineage history is kept.` });
      setConfirmDelete(false);
      onChanged(null);
    } catch (caught) {
      toast.show({ tone: "danger", title: "Delete failed", description: errorMessage(caught, "Try again in a moment.") });
    }
  };

  const metadataEntries = Object.entries(asset.metadata ?? {});

  return (
    <>
      <Drawer
        open
        onClose={onClose}
        title={asset.filename}
        subtitle={
          <span className="row">
            <StatusBadge status={asset.status} />
            <span>{humanize(asset.asset_type)}</span>
            <span aria-hidden>·</span>
            <span className="num">{formatBytes(asset.size_bytes)}</span>
          </span>
        }
        footer={
          <>
            <Button variant="primary" icon={Download} onClick={download} loading={busy === "download"} disabled={!available} title={available ? undefined : "Available once processing finishes"}>
              Download
            </Button>
            <Button icon={GitBranch} onClick={() => onOpenLineage(asset.id)}>Lineage</Button>
            <span style={{ flex: 1 }} />
            {asset.status !== "deleted" && <Button variant="ghost" icon={Trash2} onClick={() => setConfirmDelete(true)}>Delete</Button>}
          </>
        }
      >
        <div className="stack">
          <div className="drawer-preview">
            <AssetPreview asset={asset} token={token} eager controls />
          </div>
          <Tabs
            label="Asset sections"
            value={tab}
            onChange={setTab}
            items={[
              { value: "details", label: "Details", icon: Info },
              { value: "metadata", label: "Metadata", icon: FileJson, count: metadataEntries.length },
              ...(processable ? [{ value: "process" as Tab, label: "Reprocess", icon: Settings2 }] : []),
            ]}
          />

          {tab === "details" && (
            <KeyValue
              items={[
                { label: "Asset ID", value: <Identifier value={asset.id} /> },
                { label: "Type", value: humanize(asset.asset_type) },
                { label: "Media type", value: asset.media_type },
                { label: "Size", value: <span className="num">{formatBytes(asset.size_bytes)} <span className="muted">({asset.size_bytes.toLocaleString()} bytes)</span></span> },
                { label: "Created", value: <span title={formatDateTime(asset.created_at)}>{relativeTime(asset.created_at)}</span> },
                { label: "Updated", value: <span title={formatDateTime(asset.updated_at)}>{relativeTime(asset.updated_at)}</span> },
                { label: "Storage key", value: <Identifier value={asset.object_key} />, info: "Where the bytes live in object storage. Keys are prefixed by workspace." },
                { label: "Version", value: <span className="mono">{asset.object_version}</span> },
                {
                  label: "Access",
                  info: "Private: only your workspace. Restricted: your workspace, and every read is recorded in the audit log. Public: anyone with the link; served from the CDN. Only administrators can make an asset public.",
                  value: (
                    <Select
                      size="sm"
                      aria-label="Who can read this asset"
                      value={asset.visibility}
                      onChange={(next) => void changeVisibility(next as AssetVisibility)}
                      disabled={asset.status === "deleted" || busy === "visibility"}
                      options={VISIBILITY_OPTIONS}
                    />
                  ),
                },
                ...(asset.checksum_sha256
                  ? [{
                      label: "SHA-256",
                      value: (
                        <span className="row" style={{ gap: 8 }}>
                          <Identifier value={asset.checksum_sha256} short />
                          {asset.checksum_verified_at && <Badge tone="success" icon={ShieldCheck}>Verified</Badge>}
                        </span>
                      ),
                      info: asset.checksum_verified_at
                        ? `Computed by the server from the stored bytes on ${new Date(asset.checksum_verified_at).toLocaleString()}.`
                        : asset.status === "verifying"
                          ? "The server is hashing the stored bytes. The file can be downloaded once they match."
                          : "Declared by the client and not yet checked by the server.",
                    }]
                  : []),
              ]}
            />
          )}

          {tab === "metadata" && (
            <div className="stack">
              {!editing ? (
                <>
                  {metadataEntries.length ? (
                    <KeyValue
                      items={metadataEntries.map(([key, value]) => ({
                        label: key,
                        value:
                          value !== null && typeof value === "object" ? (
                            <code>{JSON.stringify(value)}</code>
                          ) : (
                            <button type="button" className="link-button" title={`Show every asset where ${key} is ${String(value)}`} onClick={() => onFilter(key, value)}>
                              {String(value)}
                            </button>
                          ),
                      }))}
                    />
                  ) : (
                    <p className="muted">No metadata yet.</p>
                  )}
                  {asset.status !== "deleted" && (
                    <div>
                      <Button icon={Pencil} onClick={() => setEditing(true)}>Edit metadata</Button>
                    </div>
                  )}
                </>
              ) : (
                <>
                  <MetadataEditor rows={rows} onChange={setRows} />
                  {Object.keys(nestedMetadata(asset.metadata ?? {})).length > 0 && (
                    <p className="muted text-sm">Details written by processing (such as video duration) are kept and are not editable here.</p>
                  )}
                  {metadataError && <Alert tone="danger">{metadataError}</Alert>}
                  <div className="row">
                    <Button variant="primary" onClick={saveMetadata} loading={busy === "save"} disabled={Object.keys(metadataErrors(rows)).length > 0}>Save metadata</Button>
                    <Button onClick={() => { setEditing(false); setRows(metadataToRows(asset.metadata ?? {})); setMetadataError(null); }}>Cancel</Button>
                  </div>
                </>
              )}
            </div>
          )}

          {tab === "process" && processable && (
            <div className="stack">
              <Alert tone="info">Creates new derived assets and links them to this one in the lineage graph. The original is not changed.</Alert>
              {asset.media_type.startsWith("video/") && <ProcessingOptions value={settings} onChange={setSettings} />}
              <div>
                <Button variant="primary" icon={Play} onClick={reprocess} loading={busy === "process"} disabled={!available || Boolean(intervalError(settings))}>
                  Start processing
                </Button>
              </div>
              {!available && <p className="muted text-sm">Available once the asset has finished its current processing.</p>}
            </div>
          )}
        </div>
      </Drawer>
      <ConfirmDialog
        open={confirmDelete}
        onCancel={() => setConfirmDelete(false)}
        onConfirm={remove}
        options={{
          title: "Delete this asset?",
          description: `${asset.filename} will be removed from the catalogue and its storage released. Lineage records are kept for audit.`,
          confirmLabel: "Delete asset",
          tone: "danger",
        }}
      />
    </>
  );
}
