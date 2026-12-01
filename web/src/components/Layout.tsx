/** Page frame: brand bar with language toggle, and for a role its own navigation (no shared sidebar). */
import type { ReactNode } from "react";
import { Link, NavLink } from "react-router";
import type { Role } from "../api/types";
import { useI18n } from "../i18n";
import { isMockMode } from "../lib/mode";
import { SCREENS, rolePath } from "../lib/roles";
import { cx } from "./ui";

function LangToggle() {
  const { t, lang, setLang } = useI18n();
  return (
    <button
      type="button"
      onClick={() => setLang(lang === "de" ? "en" : "de")}
      aria-label={t.lang.switchLabel}
      className="rounded-lg border border-paper-line bg-white px-3 py-1.5 text-sm font-medium text-ink-soft hover:border-ink-faint"
    >
      {t.lang.switchTo}
    </button>
  );
}

function Brand() {
  const { t } = useI18n();
  return (
    <Link to="/" className="flex items-center gap-2.5 text-ink">
      <svg viewBox="0 0 32 32" className="h-8 w-8" aria-hidden="true">
        <rect width="32" height="32" rx="8" fill="#0f766e" />
        <path d="M6 20h4v6H6zM12 14h4v12h-4zM18 22h4v4h-4zM24 9h4v17h-4z" fill="#ecfeff" />
      </svg>
      <span className="leading-tight">
        <span className="block text-base font-semibold">{t.common.appName}</span>
        <span className="hidden text-xs text-ink-muted sm:block">{t.common.appTagline}</span>
      </span>
    </Link>
  );
}

function DemoBanner() {
  const { t } = useI18n();
  if (!isMockMode()) return null;
  return (
    <div className="bg-ink px-4 py-1.5 text-center text-xs text-white">
      <span className="mr-2 rounded bg-white/15 px-1.5 py-0.5 font-semibold uppercase tracking-wide">{t.common.demoBadge}</span>
      {t.common.demoHint}
    </div>
  );
}

function RoleNav({ role }: { role: Role }) {
  const { t } = useI18n();
  const labels = t.nav[role];
  return (
    <nav aria-label={t.nav.main} className="border-t border-paper-line">
      <ul className="mx-auto flex max-w-6xl gap-1 overflow-x-auto px-4 [scrollbar-width:none] sm:px-6 [&::-webkit-scrollbar]:hidden">
        {SCREENS.map((s) => (
          <li key={s} className={s === "setup" ? "ml-auto" : undefined}>
            <NavLink
              to={rolePath(role, s)}
              className={({ isActive }) =>
                cx(
                  "block whitespace-nowrap border-b-2 px-3 py-3 text-sm font-medium transition-colors",
                  isActive ? "border-accent text-accent-strong" : "border-transparent text-ink-muted hover:text-ink",
                )
              }
            >
              {labels[s]}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}

export function Layout({ role, children }: { role?: Role; children: ReactNode }) {
  const { t } = useI18n();
  return (
    <div className="flex min-h-screen flex-col bg-paper">
      <DemoBanner />
      <header className="border-b border-paper-line bg-white/90 backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Brand />
          <div className="flex items-center gap-3">
            {role && (
              <Link to="/" className="hidden text-sm text-ink-muted hover:text-ink sm:inline" title={t.nav.switchRole}>
                <span className="mr-3">{t.roles[role].who}</span>
                <span className="underline underline-offset-2">{t.nav.switchRole}</span>
              </Link>
            )}
            <LangToggle />
          </div>
        </div>
        {role && <RoleNav role={role} />}
      </header>
      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6 sm:py-8">{children}</main>
      <footer className="border-t border-paper-line px-4 py-5 text-center text-xs text-ink-muted sm:px-6">{t.common.footer}</footer>
    </div>
  );
}
