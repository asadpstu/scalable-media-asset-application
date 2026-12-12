/**
 * One live pipeline event stream for the whole app (a single SSE connection).
 * Pages read events from here, and terminal events raise notifications on
 * whatever screen the user is on.
 */
import { createContext, useContext, useEffect, useRef, type ReactNode } from "react";
import type { PipelineEvent } from "@/entities";
import { useToast } from "@/shared/ui";
import { pipelinesApi } from "@/entities/pipeline/api";
import { usePipelineStream } from "@/entities/pipeline/usePipelineStream";

interface PipelineEventsApi {
  events: PipelineEvent[];
  connected: boolean;
  reconnecting: boolean;
}

const PipelineEventsContext = createContext<PipelineEventsApi>({ events: [], connected: false, reconnecting: false });

const TERMINAL: Record<string, { tone: "success" | "danger" | "warning" | "info"; title: string }> = {
  "pipeline.completed": { tone: "success", title: "Processing complete" },
  "pipeline.failed": { tone: "danger", title: "Processing failed" },
  "pipeline.dead_lettered": { tone: "danger", title: "Processing stopped permanently" },
  "pipeline.cancelled": { tone: "info", title: "Processing cancelled" },
  "pipeline.retrying": { tone: "warning", title: "Processing is retrying" },
};

export function PipelineEventsProvider({ token, onOpen, children }: { token: string; onOpen: (executionId: string) => void; children: ReactNode }) {
  const toast = useToast();
  const { events, connected, reconnecting } = usePipelineStream(token);
  const announced = useRef(new Set<number>());
  // The stream replays history in batches on connect; only events that happened
  // after this provider mounted (allowing for clock skew) are announced.
  const since = useRef(Date.now() - 5000);

  useEffect(() => {
    for (const event of events) {
      if (announced.current.has(event.id)) continue;
      announced.current.add(event.id);
      const spec = TERMINAL[event.type];
      if (!spec || new Date(event.occurred_at).getTime() < since.current) continue;
      const detail = typeof event.error === "string" ? event.error : typeof event.reason === "string" ? event.reason : undefined;
      const id = toast.show({
        tone: spec.tone,
        title: spec.title,
        description: detail ?? "Loading run details…",
        action: { label: "View details", onClick: () => onOpen(event.execution_id) },
      });
      // Events carry ids, not names: fetch the run name for a readable message.
      pipelinesApi
        .detail(token, event.execution_id)
        .then(({ execution, derived_assets }) => {
          const outputs = event.type === "pipeline.completed" && derived_assets.length ? ` · ${derived_assets.length} output(s)` : "";
          toast.update(id, { description: detail ? `${execution.name}: ${detail}` : `${execution.name}${outputs}` });
        })
        .catch(() => toast.update(id, { description: detail ?? "Open the run for details." }));
    }
  }, [events, onOpen, toast, token]);

  return <PipelineEventsContext.Provider value={{ events, connected, reconnecting }}>{children}</PipelineEventsContext.Provider>;
}

export function usePipelineEvents(): PipelineEventsApi {
  return useContext(PipelineEventsContext);
}
