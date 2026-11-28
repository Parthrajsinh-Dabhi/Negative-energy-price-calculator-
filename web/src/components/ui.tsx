/** Small presentational building blocks shared by all screens. */
import type { ButtonHTMLAttributes, ReactNode } from "react";
import type { ApiErrorBody } from "../api/types";
import { useI18n } from "../i18n";

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

export function Card({ children, className, as: Tag = "section" }: { children: ReactNode; className?: string; as?: "section" | "div" | "article" }) {
  return <Tag className={cx("rounded-2xl border border-paper-line bg-paper-card p-5 shadow-card sm:p-6", className)}>{children}</Tag>;
}

export function CardTitle({ children, hint, right }: { children: ReactNode; hint?: ReactNode; right?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0">
        <h2 className="text-lg font-semibold text-ink">{children}</h2>
        {hint && <p className="mt-0.5 text-sm text-ink-muted">{hint}</p>}
      </div>
      {right}
    </div>
  );
}

type Variant = "primary" | "secondary" | "ghost";

export function Button({
  variant = "secondary",
  className,
  children,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  const styles: Record<Variant, string> = {
    primary: "bg-accent text-white hover:bg-accent-strong disabled:bg-ink-faint",
    secondary: "border border-paper-line bg-white text-ink hover:border-ink-faint disabled:text-ink-faint",
    ghost: "text-accent hover:bg-accent-wash disabled:text-ink-faint",
  };
  return (
    <button
      type="button"
      className={cx(
        "inline-flex min-h-[2.5rem] items-center justify-center gap-2 rounded-lg px-4 py-2 text-sm font-semibold transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed",
        styles[variant],
        className,
      )}
      {...rest}
    >
      {children}
    </button>
  );
}

export function CheckIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true" className={cx("h-4 w-4 shrink-0", className)} fill="currentColor">
      <path d="M8.1 13.6 4.5 10l-1.2 1.2 4.8 4.8 9-9-1.2-1.2z" />
    </svg>
  );
}

export function AlertIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true" className={cx("h-4 w-4 shrink-0", className)} fill="currentColor">
      <path d="M10 2 1 18h18L10 2zm-.9 6h1.8v5H9.1V8zm0 6.4h1.8v1.8H9.1v-1.8z" />
    </svg>
  );
}

export function InfoIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true" className={cx("h-4 w-4 shrink-0", className)} fill="currentColor">
      <path d="M10 1.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zm.9 13.5H9.1V9h1.8v6zm0-7.6H9.1V5.6h1.8v1.8z" />
    </svg>
  );
}

/** A status chip with icon + text (never colour alone). */
export function StatusChip({ ok, children }: { ok: boolean; children: ReactNode }) {
  return (
    <span
      className={cx(
        "inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-sm font-medium",
        ok ? "bg-good-soft text-good" : "bg-neg-soft text-neg-strong",
      )}
    >
      {ok ? <CheckIcon /> : <AlertIcon />}
      {children}
    </span>
  );
}

export function Notice({ tone = "info", children }: { tone?: "info" | "warn"; children: ReactNode }) {
  return (
    <div
      role="status"
      className={cx(
        "flex items-start gap-2 rounded-xl px-4 py-3 text-sm",
        tone === "info" ? "bg-accent-wash text-accent-strong" : "bg-warn-soft text-warn",
      )}
    >
      {tone === "info" ? <InfoIcon className="mt-0.5" /> : <AlertIcon className="mt-0.5" />}
      <div>{children}</div>
    </div>
  );
}

export function Spinner({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cx("inline-block h-5 w-5 animate-spin rounded-full border-2 border-accent-soft border-t-accent", className)}
    />
  );
}

export function Loading({ title, hint }: { title: string; hint?: string }) {
  return (
    <Card>
      <div className="flex items-center gap-3" role="status" aria-live="polite">
        <Spinner />
        <div>
          <p className="font-semibold text-ink">{title}</p>
          {hint && <p className="text-sm text-ink-muted">{hint}</p>}
        </div>
      </div>
      <div className="mt-6 space-y-3" aria-hidden="true">
        <div className="h-8 w-3/4 animate-pulse rounded bg-paper-sunk" />
        <div className="h-5 w-1/2 animate-pulse rounded bg-paper-sunk" />
        <div className="h-40 animate-pulse rounded bg-paper-sunk" />
      </div>
    </Card>
  );
}

export function ErrorBox({ error, onRetry }: { error: ApiErrorBody; onRetry?: () => void }) {
  const { t, lang } = useI18n();
  return (
    <Card className="border-neg-soft">
      <div role="alert" className="flex items-start gap-3">
        <AlertIcon className="mt-1 h-5 w-5 text-neg" />
        <div className="min-w-0 flex-1">
          <p className="font-semibold text-ink">{t.common.errorTitle}</p>
          <p className="mt-1 text-ink-soft">{lang === "de" ? error.message_de : error.message_en}</p>
          {onRetry && (
            <Button className="mt-4" onClick={onRetry}>
              {t.common.retry}
            </Button>
          )}
        </div>
      </div>
    </Card>
  );
}

/** Key figure: small label, large number, optional note. */
export function Figure({ label, value, note, tone }: { label: string; value: string; note?: ReactNode; tone?: "good" | "bad" }) {
  return (
    <div className="min-w-0">
      <p className="text-sm text-ink-muted">{label}</p>
      <p
        className={cx(
          "mt-1 text-2xl font-semibold tabular-nums tracking-tight",
          tone === "good" ? "text-good" : tone === "bad" ? "text-neg-strong" : "text-ink",
        )}
      >
        {value}
      </p>
      {note && <p className="mt-1 text-sm text-ink-muted">{note}</p>}
    </div>
  );
}

export function PageTitle({ title, badge, intro }: { title: string; badge?: string; intro?: ReactNode }) {
  return (
    <header className="mb-6">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold tracking-tight text-ink sm:text-3xl">{title}</h1>
        {badge && <span className="rounded-full bg-warn-soft px-3 py-1 text-xs font-semibold uppercase tracking-wide text-warn">{badge}</span>}
      </div>
      {intro && <p className="mt-2 max-w-3xl text-ink-soft">{intro}</p>}
    </header>
  );
}
