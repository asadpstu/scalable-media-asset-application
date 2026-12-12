import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, Loader2, X, XCircle, type LucideIcon } from "lucide-react";
import { IconButton } from "./Button";

export type ToastTone = "info" | "success" | "warning" | "danger" | "progress";

export interface ToastInput {
  tone?: ToastTone;
  title: ReactNode;
  description?: ReactNode;
  action?: { label: string; onClick: () => void };
  /** ms; 0 = sticky. Defaults: errors stay 8 s, progress is sticky, others 5 s. */
  duration?: number;
}

interface ToastItem extends ToastInput {
  id: string;
}

interface ToastApi {
  show: (toast: ToastInput) => string;
  update: (id: string, toast: Partial<ToastInput>) => void;
  dismiss: (id: string) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

const ICONS: Record<ToastTone, LucideIcon> = { info: Info, success: CheckCircle2, warning: AlertTriangle, danger: XCircle, progress: Loader2 };

function defaultDuration(tone: ToastTone): number {
  return tone === "progress" ? 0 : tone === "danger" ? 8000 : 5000;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const timers = useRef(new Map<string, number>());

  const dismiss = useCallback((id: string) => {
    window.clearTimeout(timers.current.get(id));
    timers.current.delete(id);
    setToasts((items) => items.filter((item) => item.id !== id));
  }, []);

  const schedule = useCallback(
    (id: string, toast: ToastInput) => {
      window.clearTimeout(timers.current.get(id));
      const duration = toast.duration ?? defaultDuration(toast.tone ?? "info");
      if (duration > 0) timers.current.set(id, window.setTimeout(() => dismiss(id), duration));
    },
    [dismiss],
  );

  const show = useCallback(
    (toast: ToastInput) => {
      const id = crypto.randomUUID();
      setToasts((items) => [...items.slice(-4), { ...toast, id }]);
      schedule(id, toast);
      return id;
    },
    [schedule],
  );

  const update = useCallback(
    (id: string, patch: Partial<ToastInput>) => {
      setToasts((items) =>
        items.map((item) => {
          if (item.id !== id) return item;
          const next = { ...item, ...patch };
          if (patch.tone && patch.tone !== item.tone) schedule(id, next);
          return next;
        }),
      );
    },
    [schedule],
  );

  useEffect(() => () => timers.current.forEach((timer) => window.clearTimeout(timer)), []);

  // Never let a notification hide what the user is working on (WCAG 2.2 SC 2.4.11, Focus Not
  // Obscured): publish the stack's height, so the page reserves that much room at its end and
  // the browser scrolls a focused control above the stack instead of leaving it underneath.
  const region = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = region.current;
    const root = document.documentElement;
    if (!element || typeof ResizeObserver === "undefined") return;
    const publish = () => {
      const height = element.offsetHeight;
      if (height > 0) root.style.setProperty("--toast-stack", `${height + 24}px`);
      else root.style.removeProperty("--toast-stack");
    };
    const observer = new ResizeObserver(publish);
    observer.observe(element);
    publish();
    return () => {
      observer.disconnect();
      root.style.removeProperty("--toast-stack");
    };
  }, []);

  const api = useMemo(() => ({ show, update, dismiss }), [dismiss, show, update]);
  return (
    <ToastContext.Provider value={api}>
      {children}
      <div ref={region} className="toasts" aria-live="polite" aria-relevant="additions text">
        {toasts.map((toast) => {
          const tone = toast.tone ?? "info";
          const Icon = ICONS[tone];
          return (
            <div className="toast" key={toast.id} data-tone={tone === "progress" ? "info" : tone} role={tone === "danger" ? "alert" : "status"}>
              <Icon size={18} aria-hidden className={tone === "progress" ? "spin" : undefined} style={tone === "progress" ? { animation: "spin 1s linear infinite" } : undefined} />
              <div className="toast__body">
                <div className="toast__title">{toast.title}</div>
                {toast.description && <div className="toast__text">{toast.description}</div>}
                {toast.action && (
                  <button
                    type="button"
                    className="toast__action"
                    onClick={() => {
                      toast.action?.onClick();
                      dismiss(toast.id);
                    }}
                  >
                    {toast.action.label}
                  </button>
                )}
              </div>
              <IconButton icon={X} label="Dismiss notification" size="sm" onClick={() => dismiss(toast.id)} />
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const context = useContext(ToastContext);
  if (!context) throw new Error("useToast must be used inside <ToastProvider>");
  return context;
}
