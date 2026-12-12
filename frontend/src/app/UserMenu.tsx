import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { ChevronsUpDown, LogOut, Moon, ShieldCheck, Sun, type LucideIcon } from "lucide-react";
import type { CurrentUser } from "@/entities";
import { initials } from "@/shared/lib/format";

interface MenuAction {
  label: string;
  icon: LucideIcon;
  onSelect: () => void;
  tone?: "danger";
}

/** Account menu in the sidebar footer (WAI-ARIA menu button pattern). */
export function UserMenu({
  user,
  theme,
  onAccount,
  onToggleTheme,
  onSignOut,
  onSignOutEverywhere,
}: {
  user: CurrentUser | null;
  theme: "light" | "dark";
  onAccount: () => void;
  onToggleTheme: () => void;
  onSignOut: () => void;
  onSignOutEverywhere: () => void;
}) {
  const [open, setOpen] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();

  const items: MenuAction[] = [
    { label: "Account & security", icon: ShieldCheck, onSelect: onAccount },
    { label: theme === "dark" ? "Light theme" : "Dark theme", icon: theme === "dark" ? Sun : Moon, onSelect: onToggleTheme },
    { label: "Sign out", icon: LogOut, onSelect: onSignOut },
    { label: "Sign out everywhere", icon: LogOut, onSelect: onSignOutEverywhere, tone: "danger" },
  ];

  const focusItem = (index: number) => {
    const nodes = menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]');
    if (!nodes?.length) return;
    nodes[(index + nodes.length) % nodes.length].focus();
  };

  useEffect(() => {
    if (!open) return;
    focusItem(0);
    const onPointer = (event: MouseEvent) => {
      if (!menuRef.current?.contains(event.target as Node) && !buttonRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onPointer);
    return () => document.removeEventListener("mousedown", onPointer);
  }, [open]);

  const close = (refocus = true) => {
    setOpen(false);
    if (refocus) buttonRef.current?.focus();
  };

  const onMenuKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const nodes = Array.from(menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []);
    const index = nodes.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "ArrowDown") { event.preventDefault(); focusItem(index + 1); }
    else if (event.key === "ArrowUp") { event.preventDefault(); focusItem(index - 1); }
    else if (event.key === "Home") { event.preventDefault(); focusItem(0); }
    else if (event.key === "End") { event.preventDefault(); focusItem(nodes.length - 1); }
    else if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "Tab") close(false);
  };

  return (
    <div className="user-menu">
      <button
        ref={buttonRef}
        type="button"
        className="workspace-card workspace-card--button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        title={user ? `${user.tenant_name} · ${user.email}` : undefined}
        onClick={() => setOpen((value) => !value)}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <span className="avatar" aria-hidden>{initials(user?.tenant_name ?? "Workspace")}</span>
        <span className="workspace-card__text">
          <strong className="truncate">{user?.tenant_name ?? "Loading…"}</strong>
          <span className="truncate">{user?.email ?? ""}</span>
        </span>
        <ChevronsUpDown size={16} aria-hidden className="workspace-card__chevron" />
        <span className="sr-only">Account menu</span>
      </button>
      {open && (
        <div ref={menuRef} id={menuId} className="menu user-menu__popover" role="menu" aria-label="Account" onKeyDown={onMenuKey}>
          {items.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.label}
                type="button"
                role="menuitem"
                tabIndex={-1}
                className="menu__item"
                data-tone={item.tone}
                onClick={() => {
                  close();
                  item.onSelect();
                }}
              >
                <Icon size={16} aria-hidden />
                <span>{item.label}</span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
