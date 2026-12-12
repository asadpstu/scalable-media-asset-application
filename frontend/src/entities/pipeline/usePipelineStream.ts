import { useEffect, useRef, useState } from "react";
import type { PipelineEvent } from "@/entities";
import { API_BASE, UNAUTHORIZED_EVENT } from "@/shared/api/client";
import { SseParser } from "@/shared/lib/sse";

const MAX_EVENTS = 500;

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
          const params = new URLSearchParams();
          if (executionId) params.set("execution_id", executionId);
          const response = await fetch(`${API_BASE}/pipeline-events/stream?${params}`, {
            // resume from the last durable event id after any reconnect
            headers: { Authorization: `Bearer ${token}`, "Last-Event-ID": String(lastEventId.current) },
            signal: controller.signal,
          });
          if (response.status === 401) {
            window.dispatchEvent(new Event(UNAUTHORIZED_EVENT)); // expired session: stop, don't hammer
            return;
          }
          if (!response.ok || !response.body) throw new Error(`SSE connection failed (${response.status})`);
          setState({ connected: true, reconnecting: false, error: "" });
          reconnectAttempt = 0;
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          const parser = new SseParser();
          while (!stopped) {
            const { done, value } = await reader.read();
            if (done) break;
            const batch: PipelineEvent[] = [];
            for (const message of parser.push(decoder.decode(value, { stream: true }))) {
              if (!message.data) continue;
              if (message.id && /^\d+$/.test(message.id)) lastEventId.current = Number(message.id);
              batch.push(JSON.parse(message.data) as PipelineEvent);
            }
            // one state update per network chunk, not per event
            if (batch.length) setEvents((current) => [...current, ...batch].slice(-MAX_EVENTS));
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
