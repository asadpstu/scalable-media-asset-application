/** Metadata values typed as text are stored as numbers or booleans when they look like one. */
export function coerceMetadataValue(value: string): string | number | boolean {
  const text = value.trim();
  if (text === "true" || text === "false") return text === "true";
  if (text !== "" && /^-?\d+(\.\d+)?$/.test(text) && text.length < 16) return Number(text);
  return text;
}

const FILTER_TOKEN = /(?:^|\s)([A-Za-z0-9_.-]{1,64}):(?:"([^"]*)"|(\S+))/g;

/**
 * Split a search box entry into free text and exact metadata filters.
 * `robot:arm-01 grasp` → text "grasp", metadata { robot: "arm-01" }.
 * Quote values with spaces: `task:"pick and place"`.
 */
export function parseSearch(input: string): { text: string; metadata: Record<string, string | number | boolean> } {
  const metadata: Record<string, string | number | boolean> = {};
  const text = input
    .replace(FILTER_TOKEN, (_match, key: string, quoted: string | undefined, bare: string | undefined) => {
      metadata[key] = coerceMetadataValue(quoted ?? bare ?? "");
      return " ";
    })
    .replace(/\s+/g, " ")
    .trim();
  return { text, metadata };
}
