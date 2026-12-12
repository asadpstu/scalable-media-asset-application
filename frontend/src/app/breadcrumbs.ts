import type { Page } from "@/shared/lib/routing";

const ENTITY: Partial<Record<Page, string>> = { assets: "Asset", lineage: "Lineage of", pipelines: "Run" };

/** The third breadcrumb for a deep link: "Asset 3f2a9c1e…" (full id in the tooltip). */
export function entityCrumb(page: Page, id: string | undefined): { label: string; title: string } | null {
  if (!id) return null;
  if (page === "assets" && /^(type|status):/.test(id)) {
    const [kind, value] = id.split(":");
    return { label: `${kind === "type" ? "Type" : "Status"}: ${value.replace(/_/g, " ")}`, title: id };
  }
  const noun = ENTITY[page];
  if (!noun) return null;
  return { label: `${noun} ${id.length > 12 ? `${id.slice(0, 8)}…` : id}`, title: id };
}
