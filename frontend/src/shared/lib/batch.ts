/** Outcome of running one action over many items. */
export interface BatchResult<T> {
  succeeded: T[];
  failed: Array<{ item: T; error: unknown }>;
}

/**
 * Run `action` over `items` with at most `concurrency` in flight, never throwing:
 * every failure is collected so the caller can report exactly what did not happen.
 * Order of `succeeded` follows completion, not input.
 */
export async function runBatch<T>(
  items: readonly T[],
  action: (item: T) => Promise<unknown>,
  { concurrency = 3, onProgress }: { concurrency?: number; onProgress?: (done: number, total: number) => void } = {},
): Promise<BatchResult<T>> {
  const result: BatchResult<T> = { succeeded: [], failed: [] };
  let next = 0;
  let done = 0;
  const worker = async () => {
    while (next < items.length) {
      const item = items[next++];
      try {
        await action(item);
        result.succeeded.push(item);
      } catch (error) {
        result.failed.push({ item, error });
      }
      onProgress?.(++done, items.length);
    }
  };
  await Promise.all(Array.from({ length: Math.max(1, Math.min(concurrency, items.length)) }, worker));
  return result;
}

/** RFC 4180 CSV: quote every field, double embedded quotes, neutralise spreadsheet formulas. */
export function toCsv(rows: ReadonlyArray<ReadonlyArray<unknown>>): string {
  const cell = (value: unknown) => {
    let text = value == null ? "" : String(value);
    if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`; // CSV injection: never let a cell start a formula
    return `"${text.replace(/"/g, '""')}"`;
  };
  return rows.map((row) => row.map(cell).join(",")).join("\r\n");
}
