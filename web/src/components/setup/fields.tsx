/**
 * Form fields of the setup wizards: every number has a unit, a short hint, the typical value and an
 * "I don't know -> take the typical value" button. Numbers are typed in the user's format (1.234,5 in German).
 */
import { useEffect, useId, useState, type ReactNode } from "react";
import { useI18n } from "../../i18n";
import { issueText, type Issue } from "../../lib/setup/common";
import type { Lang } from "../../lib/format";
import { AlertIcon, InfoIcon, cx } from "../ui";

/** Parse a typed number: "" -> null, invalid -> NaN. German: "." groups thousands, "," is the decimal mark. */
export function parseNumber(text: string, lang: Lang): number | null {
  const s = text.trim().replace(/\s/g, "");
  if (!s) return null;
  let norm = s;
  if (lang === "de") norm = s.replace(/\.(?=\d{3}(\D|$))/g, "").replace(",", ".");
  else norm = s.replace(/,(?=\d{3}(\D|$))/g, "");
  if (!/^-?\d*\.?\d+$|^-?\d+\.?$/.test(norm)) return Number.NaN;
  return Number(norm);
}

/** Number as it is shown in an input (no thousands separators, so editing stays simple). */
export function inputText(v: number | null, lang: Lang): string {
  if (v === null || !Number.isFinite(v)) return "";
  const s = String(Number(v.toFixed(6)));
  return lang === "de" ? s.replace(".", ",") : s;
}

export function IssueList({ issues, showErrors }: { issues: Issue[]; showErrors: boolean }) {
  const { t, f } = useI18n();
  const shown = issues.filter((i) => i.level === "note" || showErrors);
  if (!shown.length) return null;
  return (
    <ul className="mt-1.5 space-y-1">
      {shown.map((i, k) => (
        <li
          key={`${i.code}-${k}`}
          className={cx("flex items-start gap-1.5 text-sm", i.level === "error" ? "text-neg-strong" : "text-warn")}
        >
          {i.level === "error" ? <AlertIcon className="mt-0.5" /> : <InfoIcon className="mt-0.5" />}
          <span>{issueText(i, t, f)}</span>
        </li>
      ))}
    </ul>
  );
}

function Label({ htmlFor, children, optional }: { htmlFor?: string; children: ReactNode; optional?: boolean }) {
  const { t } = useI18n();
  return (
    <label htmlFor={htmlFor} className="block text-sm font-medium text-ink">
      {children}
      {optional && <span className="ml-1.5 text-xs font-normal text-ink-muted">({t.setup.optional})</span>}
    </label>
  );
}

export interface NumFieldProps {
  label: string;
  hint?: string;
  unit: string;
  value: number | null;
  onChange: (v: number | null) => void;
  /** typical value; with onTypical the "I don't know" button appears */
  typical?: number | null;
  onTypical?: () => void;
  usedTypical?: boolean;
  digits?: number;
  issues?: Issue[];
  showErrors?: boolean;
  optional?: boolean;
  extra?: ReactNode;
}

export function NumField({
  label,
  hint,
  unit,
  value,
  onChange,
  typical,
  onTypical,
  usedTypical,
  digits = 2,
  issues = [],
  showErrors = false,
  optional,
  extra,
}: NumFieldProps) {
  const { t, f, lang } = useI18n();
  const id = useId();
  const [text, setText] = useState(() => inputText(value, lang));
  const [invalid, setInvalid] = useState(false);

  // follow outside changes (typical value, preset, import) without fighting the user's typing
  useEffect(() => {
    const parsed = parseNumber(text, lang);
    if (!(parsed === value || (parsed !== null && value !== null && Math.abs(parsed - value) < 1e-9))) {
      setText(inputText(value, lang));
      setInvalid(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, lang]);

  const hasError = showErrors && (invalid || issues.some((i) => i.level === "error"));
  const typicalText = typical !== null && typical !== undefined ? f.unit(typical, unit, Number.isInteger(typical) ? 0 : digits) : null;
  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-x-2">
        <Label htmlFor={id} optional={optional}>
          {label}
        </Label>
        {usedTypical && (
          <span className="rounded bg-warn-soft px-1.5 py-0.5 text-[11px] font-semibold text-warn">{t.setup.typicalUsed}</span>
        )}
      </div>
      <div className="mt-1 flex items-stretch">
        <div className="flex min-w-0 flex-1 items-stretch">
          <input
            id={id}
            type="text"
            inputMode="decimal"
            autoComplete="off"
            value={text}
            placeholder={typical !== null && typical !== undefined ? inputText(typical, lang) : undefined}
            aria-invalid={hasError || undefined}
            aria-describedby={`${id}-hint`}
            onChange={(e) => {
              setText(e.target.value);
              const v = parseNumber(e.target.value, lang);
              if (v !== null && Number.isNaN(v)) {
                setInvalid(true);
                return;
              }
              setInvalid(false);
              onChange(v);
            }}
            className={cx("input min-w-0 rounded-r-none", hasError && "input-error")}
          />
          <span className="flex shrink-0 items-center whitespace-nowrap rounded-r-lg border border-l-0 border-paper-line bg-paper-sunk px-2.5 text-sm text-ink-muted">
            {unit}
          </span>
        </div>
      </div>
      <p id={`${id}-hint`} className="mt-1 text-xs text-ink-muted">
        {[hint, typicalText ? t.setup.typical(typicalText) : null].filter(Boolean).join(", ")}
      </p>
      {/* empty already means "typical": offer the way back only after the user typed something else */}
      {onTypical && typicalText && !usedTypical && value !== null && value !== undefined && value !== typical && (
        <button
          type="button"
          onClick={onTypical}
          className="mt-1 text-left text-xs font-semibold text-accent underline-offset-2 hover:underline"
        >
          {t.setup.unknownLong(typicalText)}
        </button>
      )}
      {showErrors && invalid && <p className="mt-1 text-sm text-neg-strong">{t.issues.required}</p>}
      <IssueList issues={issues} showErrors={showErrors} />
      {extra}
    </div>
  );
}

export function TextField({
  label,
  hint,
  value,
  onChange,
  issues = [],
  showErrors = false,
}: {
  label: string;
  hint?: string;
  value: string;
  onChange: (v: string) => void;
  issues?: Issue[];
  showErrors?: boolean;
}) {
  const id = useId();
  const hasError = showErrors && issues.some((i) => i.level === "error");
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <input
        id={id}
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-invalid={hasError || undefined}
        className={cx("input mt-1", hasError && "input-error")}
      />
      {hint && <p className="mt-1 text-xs text-ink-muted">{hint}</p>}
      <IssueList issues={issues} showErrors={showErrors} />
    </div>
  );
}

export function SelectField<T extends string>({
  label,
  hint,
  value,
  options,
  onChange,
}: {
  label: string;
  hint?: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
}) {
  const id = useId();
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <select id={id} value={value} onChange={(e) => onChange(e.target.value as T)} className="input mt-1">
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      {hint && <p className="mt-1 text-xs text-ink-muted">{hint}</p>}
    </div>
  );
}

export function Toggle({ label, hint, checked, onChange }: { label: string; hint?: string; checked: boolean; onChange: (v: boolean) => void }) {
  const id = useId();
  return (
    <div className="flex items-start gap-3">
      <input
        id={id}
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="mt-0.5 h-5 w-5 shrink-0 rounded border-paper-line accent-accent"
      />
      <div>
        <label htmlFor={id} className="text-sm font-medium text-ink">
          {label}
        </label>
        {hint && <p className="text-xs text-ink-muted">{hint}</p>}
      </div>
    </div>
  );
}

/** A small segmented choice (radio group). */
export function Choice<T extends string>({
  label,
  hint,
  value,
  options,
  onChange,
}: {
  label: string;
  hint?: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
}) {
  const name = useId();
  return (
    <fieldset>
      <legend className="text-sm font-medium text-ink">{label}</legend>
      <div className="mt-1 flex flex-wrap gap-2">
        {options.map((o) => (
          <label
            key={o.value}
            className={cx(
              "cursor-pointer rounded-lg border px-3 py-2 text-sm",
              value === o.value ? "border-accent bg-accent-wash font-semibold text-accent-strong" : "border-paper-line bg-white text-ink-soft hover:border-ink-faint",
            )}
          >
            <input type="radio" name={name} value={o.value} checked={value === o.value} onChange={() => onChange(o.value)} className="sr-only" />
            {o.label}
          </label>
        ))}
      </div>
      {hint && <p className="mt-1 text-xs text-ink-muted">{hint}</p>}
    </fieldset>
  );
}

/** Quarter-hour options 00:00 .. 24:00 as hour numbers. */
const QUARTERS = Array.from({ length: 97 }, (_, i) => i / 4);

export function hourText(h: number): string {
  const hh = Math.floor(h);
  const mm = Math.round((h - hh) * 60);
  return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
}

/** Daily window "from – to" (may wrap midnight). */
export function HoursField({
  label,
  hint,
  from,
  to,
  onChange,
}: {
  label: string;
  hint?: string;
  from: number;
  to: number;
  onChange: (from: number, to: number) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const opts = (v: number) => {
    const list = QUARTERS.includes(v) ? QUARTERS : [...QUARTERS, v].sort((a, b) => a - b);
    return list.map((h) => (
      <option key={h} value={h}>
        {hourText(h)}
      </option>
    ));
  };
  return (
    <fieldset>
      <legend className="text-sm font-medium text-ink">{label}</legend>
      <div className="mt-1 flex items-center gap-2">
        <label htmlFor={`${id}-from`} className="text-sm text-ink-muted">
          {t.setup.hoursFrom}
        </label>
        <select id={`${id}-from`} value={from} onChange={(e) => onChange(Number(e.target.value), to)} className="input w-auto">
          {opts(from)}
        </select>
        <label htmlFor={`${id}-to`} className="text-sm text-ink-muted">
          {t.setup.hoursTo}
        </label>
        <select id={`${id}-to`} value={to} onChange={(e) => onChange(from, Number(e.target.value))} className="input w-auto">
          {opts(to)}
        </select>
        <span className="text-sm text-ink-muted">{t.common.hours}</span>
      </div>
      {hint && <p className="mt-1 text-xs text-ink-muted">{hint}</p>}
    </fieldset>
  );
}

/** A group of fields in a responsive grid. */
export function FieldGrid({ children, cols = 2 }: { children: ReactNode; cols?: 2 | 3 }) {
  return <div className={cx("grid gap-x-5 gap-y-5", cols === 3 ? "sm:grid-cols-2 lg:grid-cols-3" : "sm:grid-cols-2")}>{children}</div>;
}

export function Section({ title, hint, children }: { title?: string; hint?: string; children: ReactNode }) {
  return (
    <div className="border-t border-paper-line pt-5 first:border-t-0 first:pt-0">
      {title && <h3 className="text-base font-semibold text-ink">{title}</h3>}
      {hint && <p className="mt-0.5 text-sm text-ink-muted">{hint}</p>}
      <div className={title || hint ? "mt-4" : undefined}>{children}</div>
    </div>
  );
}
