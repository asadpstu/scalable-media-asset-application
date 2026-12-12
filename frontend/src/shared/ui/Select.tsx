/**
 * Select: a styled listbox that looks the same on every OS (native <select>
 * popups are drawn by the OS and cannot be styled).
 *
 * Keyboard (WAI-ARIA "select-only combobox"): Enter/Space/↓/↑ open, ↑/↓ move,
 * Home/End jump, typing a letter jumps to the next match, Enter selects,
 * Escape/Tab close. The list is positioned with `position: fixed` so it is
 * never clipped by a scrolling card or table.
 */
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Check, ChevronDown, type LucideIcon } from "lucide-react";

export interface SelectOption {
  value: string;
  label: string;
  /** Secondary line under the label. */
  description?: ReactNode;
  /** Right-aligned number, e.g. how many assets match. */
  count?: number;
  icon?: LucideIcon;
  disabled?: boolean;
}

export interface SelectProps {
  value: string;
  onChange: (value: string) => void;
  options: SelectOption[];
  id?: string;
  icon?: LucideIcon;
  invalid?: boolean;
  disabled?: boolean;
  size?: "sm" | "md";
  placeholder?: string;
  className?: string;
  "aria-label"?: string;
  "aria-describedby"?: string;
}

const GAP = 6;
const MAX_HEIGHT = 320;

export function Select({
  value,
  onChange,
  options,
  id,
  icon: Icon,
  invalid,
  disabled,
  size = "md",
  placeholder = "Select…",
  className,
  "aria-label": ariaLabel,
  "aria-describedby": describedBy,
}: SelectProps) {
  const listId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const typeahead = useRef({ text: "", at: 0 });
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [style, setStyle] = useState<CSSProperties>({});

  const selectedIndex = options.findIndex((option) => option.value === value);
  const selected = options[selectedIndex];
  const SelectedIcon = selected?.icon ?? Icon;

  const place = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const below = window.innerHeight - rect.bottom - GAP - 8;
    const above = rect.top - GAP - 8;
    const flip = below < Math.min(MAX_HEIGHT, 200) && above > below;
    const width = Math.max(rect.width, 220);
    const left = Math.min(Math.max(8, rect.left), window.innerWidth - width - 8);
    setStyle({
      left,
      width,
      maxHeight: Math.min(MAX_HEIGHT, flip ? above : below),
      ...(flip ? { bottom: window.innerHeight - rect.top + GAP } : { top: rect.bottom + GAP }),
    });
  }, []);

  const openList = (index = selectedIndex) => {
    if (disabled) return;
    place();
    setActive(index >= 0 ? index : firstEnabled(options));
    setOpen(true);
  };

  const close = (focusTrigger = true) => {
    setOpen(false);
    if (focusTrigger) triggerRef.current?.focus();
  };

  const choose = (index: number) => {
    const option = options[index];
    if (!option || option.disabled) return;
    if (option.value !== value) onChange(option.value);
    close();
  };

  useLayoutEffect(() => {
    if (!open) return;
    const onMove = () => place();
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!listRef.current?.contains(target) && !triggerRef.current?.contains(target)) close(false);
    };
    window.addEventListener("resize", onMove);
    window.addEventListener("scroll", onMove, true);
    document.addEventListener("pointerdown", onPointer);
    return () => {
      window.removeEventListener("resize", onMove);
      window.removeEventListener("scroll", onMove, true);
      document.removeEventListener("pointerdown", onPointer);
    };
  }, [open, place]);

  // Keep the active option visible while moving with the keyboard.
  useEffect(() => {
    if (!open || active < 0) return;
    listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active, open]);

  const move = (from: number, step: 1 | -1) => {
    for (let i = 1; i <= options.length; i += 1) {
      const next = (from + step * i + options.length) % options.length;
      if (!options[next].disabled) return next;
    }
    return from;
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    const key = event.key;
    if (!open) {
      if (["ArrowDown", "ArrowUp", "Enter", " "].includes(key)) {
        event.preventDefault();
        openList(key === "ArrowUp" && selectedIndex < 0 ? lastEnabled(options) : selectedIndex);
      }
      return;
    }
    if (key === "ArrowDown" || key === "ArrowUp") {
      event.preventDefault();
      setActive((current) => move(current < 0 ? 0 : current, key === "ArrowDown" ? 1 : -1));
    } else if (key === "Home" || key === "End") {
      event.preventDefault();
      setActive(key === "Home" ? firstEnabled(options) : lastEnabled(options));
    } else if (key === "Enter" || key === " ") {
      event.preventDefault();
      choose(active);
    } else if (key === "Escape") {
      event.preventDefault();
      close();
    } else if (key === "Tab") {
      close(false);
    } else if (key.length === 1 && /\S/.test(key)) {
      const now = Date.now();
      const state = typeahead.current;
      state.text = now - state.at > 700 ? key.toLowerCase() : state.text + key.toLowerCase();
      state.at = now;
      const start = state.text.length === 1 ? active + 1 : active;
      for (let i = 0; i < options.length; i += 1) {
        const index = (start + i) % options.length;
        if (!options[index].disabled && options[index].label.toLowerCase().startsWith(state.text)) {
          setActive(index);
          break;
        }
      }
    }
  };

  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        role="combobox"
        className={["select", size === "sm" && "select--sm", className].filter(Boolean).join(" ")}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open && active >= 0 ? `${listId}-${active}` : undefined}
        aria-label={ariaLabel}
        aria-describedby={describedBy}
        aria-invalid={invalid || undefined}
        data-invalid={invalid || undefined}
        disabled={disabled}
        onClick={() => (open ? close() : openList())}
        onKeyDown={onKeyDown}
      >
        {SelectedIcon && <SelectedIcon size={16} className="select__icon" aria-hidden />}
        <span className="select__value" data-placeholder={!selected || undefined}>{selected?.label ?? placeholder}</span>
        {selected?.count !== undefined && <span className="select__count">{selected.count.toLocaleString()}</span>}
        <ChevronDown size={16} className="select__chevron" aria-hidden />
      </button>
      {open &&
        createPortal(
          <ul ref={listRef} id={listId} role="listbox" aria-label={ariaLabel} className="listbox" style={style} tabIndex={-1}>
            {options.map((option, index) => {
              const OptionIcon = option.icon;
              const isSelected = option.value === value;
              return (
                <li
                  key={option.value}
                  id={`${listId}-${index}`}
                  role="option"
                  data-index={index}
                  aria-selected={isSelected}
                  aria-disabled={option.disabled || undefined}
                  data-active={index === active || undefined}
                  className="listbox__option"
                  onPointerMove={() => !option.disabled && setActive(index)}
                  onPointerDown={(event) => event.preventDefault()}
                  onClick={() => choose(index)}
                >
                  {OptionIcon && <span className="listbox__icon" aria-hidden><OptionIcon size={16} /></span>}
                  <span className="listbox__text">
                    <span className="listbox__label">{option.label}</span>
                    {option.description && <span className="listbox__desc">{option.description}</span>}
                  </span>
                  {option.count !== undefined && <span className="listbox__count">{option.count.toLocaleString()}</span>}
                  <Check size={16} className="listbox__check" aria-hidden />
                </li>
              );
            })}
          </ul>,
          document.body,
        )}
    </>
  );
}

function firstEnabled(options: SelectOption[]): number {
  return options.findIndex((option) => !option.disabled);
}

function lastEnabled(options: SelectOption[]): number {
  for (let i = options.length - 1; i >= 0; i -= 1) if (!options[i].disabled) return i;
  return -1;
}
