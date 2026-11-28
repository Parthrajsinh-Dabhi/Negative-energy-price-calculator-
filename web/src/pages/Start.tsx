/** Start: two big role cards, example chips below. Both roles are separated from the first click. */
import { Link } from "react-router";
import type { Role } from "../api/types";
import { Layout } from "../components/Layout";
import { ErrorBox, Spinner, cx } from "../components/ui";
import { useI18n } from "../i18n";
import { SAMPLE_IDS, rolePath } from "../lib/roles";
import { useSetupStore } from "../state/setup";
import { useSampleLoader } from "../state/useSampleLoader";

function RoleIcon({ role }: { role: Role }) {
  return role === "consumer" ? (
    <svg viewBox="0 0 48 48" className="h-12 w-12" aria-hidden="true">
      <rect x="2" y="2" width="44" height="44" rx="12" fill="#f0fdfa" />
      <path d="M12 34V20l8 5v-5l8 5v-5l8 5v9z" fill="none" stroke="#0f766e" strokeWidth="2.4" strokeLinejoin="round" />
      <path d="M27 9l-4 8h5l-4 8" fill="none" stroke="#b45309" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ) : (
    <svg viewBox="0 0 48 48" className="h-12 w-12" aria-hidden="true">
      <rect x="2" y="2" width="44" height="44" rx="12" fill="#f0fdfa" />
      <rect x="10" y="22" width="18" height="14" rx="2" fill="none" stroke="#0f766e" strokeWidth="2.4" />
      <path d="M33 36V18a4 4 0 0 1 8 0v18" fill="none" stroke="#0f766e" strokeWidth="2.4" />
      <path d="M15 17c0-3 3-3 3-6M21 17c0-3 3-3 3-6" fill="none" stroke="#b45309" strokeWidth="2.2" strokeLinecap="round" />
    </svg>
  );
}

export function Start() {
  const { t, f } = useI18n();
  const store = useSetupStore();
  const { load: startSample, loadingId, error } = useSampleLoader();

  const roles: Role[] = ["consumer", "chp"];
  return (
    <Layout>
      <section className="mx-auto max-w-4xl pb-4 pt-2 sm:pt-6">
        <h1 className="text-3xl font-semibold leading-tight tracking-tight text-ink sm:text-4xl">{t.start.heading}</h1>
        <p className="mt-4 max-w-2xl text-lg text-ink-soft">{t.start.intro}</p>
      </section>

      <section aria-labelledby="pick" className="mx-auto mt-6 max-w-4xl">
        <h2 id="pick" className="sr-only">
          {t.start.pick}
        </h2>
        <div className="grid gap-4 md:grid-cols-2">
          {roles.map((role) => {
            const saved = store.get(role);
            return (
              <div key={role} className="flex flex-col rounded-2xl border border-paper-line bg-white p-6 shadow-card">
                <RoleIcon role={role} />
                <p className="mt-4 text-sm font-medium uppercase tracking-wide text-accent">{t.roles[role].who}</p>
                <h3 className="mt-1 text-2xl font-semibold text-ink">{t.roles[role].title}</h3>
                <p className="mt-2 flex-1 text-ink-soft">{t.roles[role].text}</p>
                {saved && <p className="mt-3 text-sm text-ink-muted">{t.start.saved(saved.site.name)}</p>}
                <div className="mt-5 flex flex-wrap gap-2">
                  <Link
                    to={rolePath(role, saved ? "tomorrow" : "setup")}
                    className="inline-flex min-h-[2.75rem] items-center rounded-lg bg-accent px-5 text-base font-semibold text-white hover:bg-accent-strong"
                  >
                    {saved ? t.start.continue : t.start.setupFirst}
                  </Link>
                </div>
                <div className="mt-5 border-t border-paper-line pt-4">
                  <p className="text-sm text-ink-muted">{t.start.examplesTitle}</p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {SAMPLE_IDS[role].map((id) => (
                      <button
                        key={id}
                        type="button"
                        disabled={loadingId !== null}
                        onClick={() => void startSample(id)}
                        aria-busy={loadingId === id}
                        className={cx(
                          "inline-flex items-center gap-2 rounded-full border border-paper-line bg-paper px-3.5 py-1.5 text-sm font-medium text-ink-soft hover:border-accent hover:text-accent-strong disabled:opacity-60",
                          loadingId === id && "border-accent text-accent-strong",
                        )}
                      >
                        {loadingId === id && <Spinner className="h-3.5 w-3.5" />}
                        {t.samples[id] ?? id}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
        <p className="mt-3 text-sm text-ink-muted">{t.start.examplesHint}</p>
        {error && (
          <div className="mt-4">
            <ErrorBox error={error} />
          </div>
        )}
      </section>

      <section className="mx-auto mt-12 max-w-4xl">
        <ol className="grid gap-6 sm:grid-cols-3">
          {t.start.steps.map((s, i) => (
            <li key={s.title} className="flex gap-3">
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-accent-wash font-semibold tabular-nums text-accent-strong">
                {f.num(i + 1)}
              </span>
              <div>
                <p className="font-semibold text-ink">{s.title}</p>
                <p className="mt-1 text-sm text-ink-soft">{s.text}</p>
              </div>
            </li>
          ))}
        </ol>
      </section>
    </Layout>
  );
}
