import { useCallback, useEffect, useRef, useState, type DependencyList } from "react";
import { errorMessage } from "@/shared/api/client";

export interface AsyncState<T> {
  data: T | null;
  error: string | null;
  /** True only for the first load (no data yet); refreshes keep showing data. */
  loading: boolean;
  refreshing: boolean;
  reload: () => Promise<void>;
  setData: (value: T | null | ((current: T | null) => T | null)) => void;
}

/**
 * One loader for every panel: stale responses are ignored, errors become a
 * readable message, and a refresh keeps the previous data on screen.
 */
export function useAsync<T>(load: () => Promise<T>, deps: DependencyList): AsyncState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(true);
  const generation = useRef(0);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- deps are supplied by the caller
  const loader = useCallback(load, deps);

  const reload = useCallback(async () => {
    const current = ++generation.current;
    setPending(true);
    try {
      const value = await loader();
      if (current === generation.current) {
        setData(value);
        setError(null);
      }
    } catch (caught) {
      if (current === generation.current) setError(errorMessage(caught, "Unable to load"));
    } finally {
      if (current === generation.current) setPending(false);
    }
  }, [loader]);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { data, error, loading: pending && data === null, refreshing: pending && data !== null, reload, setData };
}

/** Calls `callback` at most once per `wait` ms while `trigger` keeps changing. */
export function useThrottledEffect(callback: () => void, trigger: unknown, wait = 1500) {
  const last = useRef(0);
  const timer = useRef<number>();
  const saved = useRef(callback);
  saved.current = callback;
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    const elapsed = Date.now() - last.current;
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      last.current = Date.now();
      saved.current();
    }, Math.max(0, wait - elapsed));
    return () => window.clearTimeout(timer.current);
  }, [trigger, wait]);
}
