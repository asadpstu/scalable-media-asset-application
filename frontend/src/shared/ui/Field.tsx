import {
  forwardRef,
  useId,
  type InputHTMLAttributes,
  type ReactElement,
  type ReactNode,
  type TextareaHTMLAttributes,
} from "react";
import { AlertCircle, Check, X, type LucideIcon } from "lucide-react";
import { InfoTip } from "./Tooltip";

interface FieldProps {
  label: ReactNode;
  /** Long explanations live behind an info icon instead of cluttering the form. */
  info?: ReactNode;
  hint?: ReactNode;
  error?: string | null;
  optional?: boolean;
  className?: string;
  children: (ids: { id: string; describedBy?: string; invalid: boolean }) => ReactElement;
}

/** Label + control + hint/error wiring with correct aria relationships. */
export function Field({ label, info, hint, error, optional, className, children }: FieldProps) {
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const describedBy = [error ? errorId : null, hint ? hintId : null].filter(Boolean).join(" ") || undefined;
  return (
    <div className={["field", className].filter(Boolean).join(" ")}>
      <div className="field__label">
        <label htmlFor={id}>{label}</label>
        {optional && <span className="field__optional">(optional)</span>}
        {info && <InfoTip label={`About ${typeof label === "string" ? label : "this field"}`}>{info}</InfoTip>}
      </div>
      {children({ id, describedBy, invalid: Boolean(error) })}
      {error ? (
        <span className="field__error" id={errorId} role="alert">
          <AlertCircle size={13} aria-hidden />
          {error}
        </span>
      ) : (
        hint && <span className="field__hint" id={hintId}>{hint}</span>
      )}
    </div>
  );
}

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "size"> {
  icon?: LucideIcon;
  suffix?: ReactNode;
  invalid?: boolean;
  size?: "sm" | "md";
  onClear?: () => void;
}

export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  { icon: Icon, suffix, invalid, size = "md", onClear, className, ...rest },
  ref,
) {
  return (
    <div className={["control", size === "sm" && "control--sm", className].filter(Boolean).join(" ")} data-invalid={invalid || undefined}>
      {Icon && <Icon size={16} aria-hidden />}
      <input ref={ref} aria-invalid={invalid || undefined} {...rest} />
      {onClear && rest.value ? (
        <button type="button" className="control__clear" onClick={onClear} aria-label="Clear">
          <X size={14} aria-hidden />
        </button>
      ) : null}
      {suffix && <span className="control__suffix">{suffix}</span>}
    </div>
  );
});

export interface TextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  invalid?: boolean;
}

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaProps>(function Textarea({ invalid, className, ...rest }, ref) {
  return (
    <div className={["control", "control--textarea", className].filter(Boolean).join(" ")} data-invalid={invalid || undefined}>
      <textarea ref={ref} aria-invalid={invalid || undefined} {...rest} />
    </div>
  );
});

export function Checkbox({
  label,
  description,
  ...rest
}: Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & { label: ReactNode; description?: ReactNode }) {
  return (
    <label className="check">
      <input type="checkbox" {...rest} />
      <span className="check__text">
        <span>{label}</span>
        {description && <small>{description}</small>}
      </span>
    </label>
  );
}

export interface Choice<T extends string> {
  value: T;
  title: ReactNode;
  description?: ReactNode;
  icon?: LucideIcon;
  badge?: ReactNode;
  disabled?: boolean;
}

/** A radio group rendered as selectable cards (keyboard: arrow keys move between options). */
export function ChoiceGroup<T extends string>({
  name,
  value,
  onChange,
  options,
  label,
  minWidth = 200,
}: {
  name: string;
  value: T;
  onChange: (value: T) => void;
  options: Array<Choice<T>>;
  label: string;
  minWidth?: number;
}) {
  return (
    <div className="choices" role="radiogroup" aria-label={label} style={{ ["--choice-min" as string]: `${minWidth}px` }}>
      {options.map((option) => {
        const Icon = option.icon;
        const checked = option.value === value;
        return (
          <label className="choice" data-checked={checked} key={option.value} aria-disabled={option.disabled || undefined}>
            <input type="radio" name={name} value={option.value} checked={checked} disabled={option.disabled} onChange={() => onChange(option.value)} />
            <span className="choice__top">
              {Icon && <span className="choice__icon" aria-hidden><Icon size={18} /></span>}
              <span className="choice__mark" aria-hidden><Check size={12} strokeWidth={3} /></span>
            </span>
            <span className="choice__title">
              {option.title}
              {option.badge}
            </span>
            {option.description && <span className="choice__desc">{option.description}</span>}
          </label>
        );
      })}
    </div>
  );
}

export function Segmented<T extends string>({
  value,
  onChange,
  options,
  label,
}: {
  value: T;
  onChange: (value: T) => void;
  options: Array<{ value: T; label: ReactNode; icon?: LucideIcon; title?: string }>;
  label: string;
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((option) => {
        const Icon = option.icon;
        return (
          <button type="button" key={option.value} aria-pressed={option.value === value} title={option.title} onClick={() => onChange(option.value)}>
            {Icon && <Icon size={15} aria-hidden />}
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
