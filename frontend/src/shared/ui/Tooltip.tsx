import {
  cloneElement,
  isValidElement,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type MutableRefObject,
  type ReactElement,
  type ReactNode,
  type Ref,
} from "react";
import { createPortal } from "react-dom";
import { Info } from "lucide-react";

interface Position {
  top: number;
  left: number;
}

const GAP = 8;

function mergeRefs<T>(...refs: Array<Ref<T> | undefined>) {
  return (node: T | null) => {
    for (const ref of refs) {
      if (typeof ref === "function") ref(node);
      else if (ref) (ref as MutableRefObject<T | null>).current = node;
    }
  };
}

/** Places the bubble above (or below when there is no room), clamped to the viewport. */
function place(anchor: DOMRect, bubble: { width: number; height: number }): Position {
  const above = anchor.top - bubble.height - GAP;
  const top = above >= 8 ? above : anchor.bottom + GAP;
  const centred = anchor.left + anchor.width / 2 - bubble.width / 2;
  const left = Math.min(Math.max(8, centred), window.innerWidth - bubble.width - 8);
  return { top, left };
}

function useFloating(open: boolean) {
  const anchorRef = useRef<HTMLElement | null>(null);
  const bubbleRef = useRef<HTMLDivElement | null>(null);
  const [position, setPosition] = useState<Position>({ top: -9999, left: -9999 });

  useEffect(() => {
    if (!open) return;
    const update = () => {
      if (!anchorRef.current || !bubbleRef.current) return;
      setPosition(place(anchorRef.current.getBoundingClientRect(), bubbleRef.current.getBoundingClientRect()));
    };
    update();
    window.addEventListener("scroll", update, true);
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update, true);
      window.removeEventListener("resize", update);
    };
  }, [open]);

  return { anchorRef, bubbleRef, position };
}

/**
 * Hover/focus tooltip rendered in a portal (never clipped by scroll containers).
 * The child must accept a ref and standard event props.
 */
export function Tooltip({ content, children }: { content: ReactNode; children: ReactElement }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const { anchorRef, bubbleRef, position } = useFloating(open);
  if (!isValidElement(children) || !content) return children;
  const child = children as ReactElement<Record<string, unknown>> & { ref?: Ref<HTMLElement> };
  const props = child.props as Record<string, ((event: unknown) => void) | undefined>;
  // keep the child's own ref and handlers: the tooltip only adds behaviour
  const chain = (name: string, own: () => void) => (event: unknown) => {
    own();
    props[name]?.(event);
  };
  return (
    <>
      {cloneElement(child, {
        ref: mergeRefs(anchorRef, child.ref),
        onMouseEnter: chain("onMouseEnter", () => setOpen(true)),
        onMouseLeave: chain("onMouseLeave", () => setOpen(false)),
        // keyboard focus only: a mouse click must not leave a tooltip stuck open
        onFocus: (event: { target: EventTarget | null }) => {
          if ((event.target as Element | null)?.matches?.(":focus-visible")) setOpen(true);
          props.onFocus?.(event);
        },
        onClick: chain("onClick", () => setOpen(false)),
        onBlur: chain("onBlur", () => setOpen(false)),
        "aria-describedby": open ? id : undefined,
      })}
      {open &&
        createPortal(
          <div ref={bubbleRef} role="tooltip" id={id} className="tooltip" style={position}>
            {content}
          </div>,
          document.body,
        )}
    </>
  );
}

/**
 * The "ⓘ" affordance: explanatory text stays out of the layout until asked for.
 * Works with hover, keyboard focus and tap (touch devices have no hover).
 */
export function InfoTip({ children, label = "More information", size = 15 }: { children: ReactNode; label?: string; size?: number }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const { anchorRef, bubbleRef, position } = useFloating(open);

  const close = useCallback(() => setOpen(false), []);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && close();
    const onPointer = (event: PointerEvent) => {
      if (!anchorRef.current?.contains(event.target as Node)) close();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onPointer);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onPointer);
    };
  }, [anchorRef, close, open]);

  return (
    <>
      <button
        ref={(node) => {
          anchorRef.current = node;
        }}
        type="button"
        className="info-tip"
        aria-label={label}
        aria-expanded={open}
        aria-describedby={open ? id : undefined}
        onMouseEnter={() => setOpen(true)}
        onMouseLeave={close}
        onFocus={(event) => event.currentTarget.matches(":focus-visible") && setOpen(true)}
        onBlur={close}
        onClick={(event) => {
          // open, never toggle: on touch the emulated hover already opened it
          event.stopPropagation();
          setOpen(true);
        }}
      >
        <Info size={size} aria-hidden />
      </button>
      {open &&
        createPortal(
          <div ref={bubbleRef} role="tooltip" id={id} className="tooltip" style={position}>
            {children}
          </div>,
          document.body,
        )}
    </>
  );
}
