/** Key/value metadata editor: no JSON needed for the common case. */
import { Plus, Trash2 } from "lucide-react";
import { Button, IconButton, Input } from "@/shared/ui";
import { coerceMetadataValue } from "@/shared/lib/metadata";

export interface MetadataRow {
  id: string;
  key: string;
  value: string;
}

const KEY_PATTERN = /^[A-Za-z0-9_.-]{1,64}$/;

export function newRow(key = "", value = ""): MetadataRow {
  return { id: crypto.randomUUID(), key, value };
}


/** Scalar entries become editable rows; nested values written by processing are kept as they are. */
export function metadataToRows(metadata: Record<string, unknown>): MetadataRow[] {
  return Object.entries(metadata)
    .filter(([, value]) => value === null || typeof value !== "object")
    .map(([key, value]) => newRow(key, value == null ? "" : String(value)));
}

export function nestedMetadata(metadata: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(metadata).filter(([, value]) => value !== null && typeof value === "object"));
}

export function rowsToMetadata(rows: MetadataRow[]): Record<string, unknown> {
  return Object.fromEntries(rows.filter((row) => row.key.trim() && row.value.trim()).map((row) => [row.key.trim(), coerceMetadataValue(row.value)]));
}

export function metadataErrors(rows: MetadataRow[]): Record<string, string> {
  const errors: Record<string, string> = {};
  const seen = new Set<string>();
  for (const row of rows) {
    const key = row.key.trim();
    if (!key) {
      if (row.value.trim()) errors[row.id] = "Add a name for this value.";
      continue;
    }
    if (!KEY_PATTERN.test(key)) errors[row.id] = "Use letters, numbers, dot, dash or underscore (max 64).";
    else if (seen.has(key)) errors[row.id] = "This name is already used.";
    else if (row.value.length > 1000) errors[row.id] = "Value is too long (max 1,000 characters).";
    seen.add(key);
  }
  return errors;
}

export function MetadataEditor({ rows, onChange }: { rows: MetadataRow[]; onChange: (rows: MetadataRow[]) => void }) {
  const errors = metadataErrors(rows);
  const update = (id: string, patch: Partial<MetadataRow>) => onChange(rows.map((row) => (row.id === id ? { ...row, ...patch } : row)));
  return (
    <div className="stack" style={{ gap: 8 }}>
      {rows.length > 0 && (
        <div className="meta-grid meta-grid--head" aria-hidden>
          <span>Name</span>
          <span>Value</span>
          <span />
        </div>
      )}
      {rows.map((row, index) => (
        <div key={row.id}>
          <div className="meta-grid">
            <Input
              size="sm"
              aria-label={`Metadata name ${index + 1}`}
              placeholder="e.g. robot"
              value={row.key}
              invalid={Boolean(errors[row.id])}
              maxLength={64}
              onChange={(event) => update(row.id, { key: event.target.value })}
            />
            <Input size="sm" aria-label={`Metadata value ${index + 1}`} placeholder="e.g. arm-01" value={row.value} maxLength={1000} onChange={(event) => update(row.id, { value: event.target.value })} />
            <IconButton icon={Trash2} label={`Remove ${row.key || "row"}`} size="sm" onClick={() => onChange(rows.filter((item) => item.id !== row.id))} />
          </div>
          {errors[row.id] && <div className="field__error" style={{ marginTop: 4 }}>{errors[row.id]}</div>}
        </div>
      ))}
      <div>
        <Button size="sm" icon={Plus} onClick={() => onChange([...rows, newRow()])} disabled={rows.length >= 50}>Add tag</Button>
      </div>
    </div>
  );
}
