import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { Tooltip } from "./Tooltip";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  icon?: LucideIcon;
  iconRight?: LucideIcon;
  loading?: boolean;
  block?: boolean;
}

const ICON_SIZE: Record<ButtonSize, number> = { sm: 15, md: 16, lg: 18 };

/** The only button in the app. `loading` keeps the width stable and blocks double submits. */
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "md", icon: Icon, iconRight: IconRight, loading = false, block, className, children, disabled, type = "button", ...rest },
  ref,
) {
  const classes = ["btn", `btn--${variant}`, size !== "md" && `btn--${size}`, block && "btn--block", className].filter(Boolean).join(" ");
  return (
    <button ref={ref} type={type} className={classes} disabled={disabled || loading} aria-busy={loading || undefined} {...rest}>
      {loading ? <span className="btn__spinner" aria-hidden /> : Icon && <Icon size={ICON_SIZE[size]} aria-hidden />}
      {children}
      {IconRight && !loading && <IconRight size={ICON_SIZE[size]} aria-hidden />}
    </button>
  );
});

export interface IconButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children"> {
  icon: LucideIcon;
  /** Required: used as the accessible name and the tooltip. */
  label: string;
  variant?: ButtonVariant;
  size?: Exclude<ButtonSize, "lg">;
  badge?: ReactNode;
}

/** Icon-only button: always has an accessible label and a tooltip. */
export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  { icon: Icon, label, variant = "ghost", size = "md", className, badge, type = "button", ...rest },
  ref,
) {
  return (
    <Tooltip content={label}>
      <button
        ref={ref}
        type={type}
        aria-label={label}
        className={["btn", `btn--${variant}`, "btn--icon", size === "sm" && "btn--sm", className].filter(Boolean).join(" ")}
        {...rest}
      >
        <Icon size={size === "sm" ? 15 : 18} aria-hidden />
        {badge}
      </button>
    </Tooltip>
  );
});
