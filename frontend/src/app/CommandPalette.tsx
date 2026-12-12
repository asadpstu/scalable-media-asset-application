/**
 * ⌘K / Ctrl+K: jump to any page, run common actions, find an asset by name,
 * or paste an asset UUID to open it directly. No guessing where things live.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ArrowRight, CornerDownLeft, FileBox, GitBranch, LogOut, Moon, Search, Sun, Upload, type LucideIcon } from "lucide-react";
import { isAssetId, type Asset } from "@/entities";
import { assetsApi } from "@/entities/asset/api";
import { formatBytes, humanize, relativeTime } from "@/shared/lib/format";
import { NAVIGATION } from "./navigation";
import type { Route } from "@/shared/lib/routing";


interface Command {
  id: string;
  group: string;
  label: string;
  hint?: string;
  icon: LucideIcon;
  run: () => void;
}

export function CommandPalette({
  open,
  onClose,
  token,
  isPlatformAdmin,
  theme,
  onNavigate,
  onToggleTheme,
  onSignOut,
}: {
  open: boolean;
  onClose: () => void;
  token: string;
  isPlatformAdmin: boolean;
  theme: "light" | "dark";
  onNavigate: (route: Route) => void;
  onToggleTheme: () => void;
  onSignOut: () => void;
}) {
  const [query, setQuery] = useState("");
  const [assets, setAssets] = useState<Asset[]>([]);
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setAssets([]);
    setActive(0);
    const previous = document.activeElement as HTMLElement | null;
    window.setTimeout(() => inputRef.current?.focus(), 0);
    return () => previous?.focus?.();
  }, [open]);

  // Debounced asset name search.
  useEffect(() => {
    const text = query.trim();
    if (!open || text.length < 2 || isAssetId(text)) {
      setAssets([]);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      assetsApi
        .search(token, { query: text, page_size: 6 }, controller.signal)
        .then((result) => setAssets(result.items))
        .catch(() => undefined);
    }, 200);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [open, query, token]);

  const commands = useMemo<Command[]>(() => {
    const text = query.trim().toLowerCase();
    const go = (route: Route) => () => {
      onNavigate(route);
      onClose();
    };
    const list: Command[] = [];
    if (isAssetId(text)) {
      list.push(
        { id: "open-asset", group: "Asset ID", label: "Open asset details", hint: text.slice(0, 8), icon: FileBox, run: go({ page: "assets", id: text }) },
        { id: "open-lineage", group: "Asset ID", label: "Open asset lineage", hint: text.slice(0, 8), icon: GitBranch, run: go({ page: "lineage", id: text }) },
      );
    }
    for (const asset of assets) {
      list.push({
        id: `asset-${asset.id}`,
        group: "Assets",
        label: asset.filename,
        hint: `${humanize(asset.asset_type)} · ${formatBytes(asset.size_bytes)} · ${relativeTime(asset.created_at)}`,
        icon: FileBox,
        run: go({ page: "assets", id: asset.id }),
      });
    }
    const pages = NAVIGATION.filter((item) => !item.platformAdminOnly || isPlatformAdmin).map<Command>((item) => ({
      id: `page-${item.page}`,
      group: "Go to",
      label: item.label,
      hint: item.description,
      icon: item.icon,
      run: go({ page: item.page }),
    }));
    const actions: Command[] = [
      { id: "upload", group: "Actions", label: "Upload media", icon: Upload, run: go({ page: "upload" }) },
      {
        id: "theme",
        group: "Actions",
        label: theme === "dark" ? "Switch to light theme" : "Switch to dark theme",
        icon: theme === "dark" ? Sun : Moon,
        run: () => {
          onToggleTheme();
          onClose();
        },
      },
      { id: "signout", group: "Actions", label: "Sign out", icon: LogOut, run: () => { onClose(); onSignOut(); } },
    ];
    const matches = (command: Command) => !text || command.label.toLowerCase().includes(text) || command.hint?.toLowerCase().includes(text);
    return [...list, ...pages.filter(matches), ...actions.filter(matches)];
  }, [assets, isPlatformAdmin, onClose, onNavigate, onSignOut, onToggleTheme, query, theme]);

  useEffect(() => setActive(0), [commands.length]);
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  if (!open) return null;

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActive((index) => Math.min(commands.length - 1, index + 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((index) => Math.max(0, index - 1));
    } else if (event.key === "Enter") {
      event.preventDefault();
      commands[active]?.run();
    } else if (event.key === "Escape") {
      event.preventDefault();
      onClose();
    }
  };

  let lastGroup = "";
  return createPortal(
    <div className="overlay overlay--palette" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Command palette" onKeyDown={onKeyDown}>
        <div className="palette__input">
          <Search size={18} aria-hidden />
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search pages, actions, assets, or paste an asset ID…"
            aria-label="Search commands"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-list"
            aria-activedescendant={commands[active] ? `palette-${commands[active].id}` : undefined}
          />
          <kbd>Esc</kbd>
        </div>
        <div className="palette__list" id="palette-list" role="listbox" ref={listRef}>
          {!commands.length && <div className="empty" style={{ padding: 24 }}><div className="empty__text">No results for “{query}”.</div></div>}
          {commands.map((command, index) => {
            const header = command.group !== lastGroup ? command.group : null;
            lastGroup = command.group;
            const Icon = command.icon;
            return (
              <div key={command.id}>
                {header && <div className="palette__group">{header}</div>}
                <button
                  type="button"
                  id={`palette-${command.id}`}
                  role="option"
                  data-index={index}
                  aria-selected={index === active}
                  className="palette__item"
                  onMouseMove={() => setActive(index)}
                  onClick={command.run}
                >
                  <Icon size={17} aria-hidden />
                  <span className="truncate">{command.label}</span>
                  {command.hint && <small className="truncate" style={{ maxWidth: "45%" }}>{command.hint}</small>}
                  {index === active && <ArrowRight size={15} aria-hidden />}
                </button>
              </div>
            );
          })}
        </div>
        <div className="palette__footer">
          <span><kbd>↑</kbd><kbd>↓</kbd> to move</span>
          <span><kbd><CornerDownLeft size={11} /></kbd> to open</span>
          <span><kbd>Esc</kbd> to close</span>
        </div>
      </div>
    </div>,
    document.body,
  );
}
