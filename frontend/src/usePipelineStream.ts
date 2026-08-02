import { useEffect, useRef, useState } from "react";
import { apiBase } from "./api";
import type { PipelineEvent } from "./types";

interface StreamState {
  connected: boolean;
  reconnecting: boolean;
  error: string;
}

export function usePipelineStream(token: string, executionId?: string) {
  const [events, setEvents] = useState<PipelineEvent[]>([]);
  const [state, setState] = useState<StreamState>({
    connected: false,
    reconnecting: false,
    error: "",
  });
  const lastEventId = useRef(0);

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    let stopped = false;
    let reconnectAttempt = 0;

    const connect = async () => {
      while (!stopped) {
        try {
          setState((current) => ({ ...current, reconnecting: reconnectAttempt > 0, error: "" }));
          const params = new URLSearchParams({ last_event_id: String(lastEventId.current) });
          if (executionId) params.set("execution_id", executionId);
          const response = await fetch(`${apiBase}/pipeline-events/stream?${params}`, {
            headers: { Authorization: `Bearer ${token}` },
            signal: controller.signal,
          });
          if (!response.ok || !response.body) throw new Error(`SSE connection failed (${response.status})`);
          setState({ connected: true, reconnecting: false, error: "" });
          reconnectAttempt = 0;
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          while (!stopped) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const blocks = buffer.split("\n\n");
            buffer = blocks.pop() ?? "";
            for (const block of blocks) {
              if (!block || block.startsWith(":")) continue;
              let id = 0;
              let data = "";
              for (const line of block.split("\n")) {
                if (line.startsWith("id:")) id = Number(line.slice(3).trim());
                if (line.startsWith("data:")) data += line.slice(5).trim();
              }
              if (!data) continue;
              const event = JSON.parse(data) as PipelineEvent;
              if (id) lastEventId.current = id;
              setEvents((current) => {
                const next = [...current, event];
                return next.length > 500 ? next.slice(next.length - 500) : next;
              });
            }
          }
          if (!stopped) throw new Error("SSE stream closed");
        } catch (error) {
          if (stopped || controller.signal.aborted) return;
          reconnectAttempt += 1;
          setState({
            connected: false,
            reconnecting: true,
            error: error instanceof Error ? error.message : "Stream disconnected",
          });
          await new Promise((resolve) => window.setTimeout(resolve, Math.min(8000, 500 * 2 ** reconnectAttempt)));
        }
      }
    };

    void connect();
    return () => {
      stopped = true;
      controller.abort();
    };
  }, [token, executionId]);

  return { events, setEvents, ...state };
}
