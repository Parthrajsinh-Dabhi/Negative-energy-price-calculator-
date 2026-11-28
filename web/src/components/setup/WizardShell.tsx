/**
 * Frame of both setup wizards: step bar, the step's fields, back / next / save, and a side panel with the
 * live plausibility notes, templates (from /api/samples), file export / import and the technical JSON.
 */
import { useCallback, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import type { Role, SamplesResponse, Site } from "../../api/types";
import { useI18n } from "../../i18n";
import { downloadText } from "../../lib/csv";
import { rolePath } from "../../lib/roles";
import { hasErrors, issueText, issuesFor, type Issue } from "../../lib/setup/common";
import { exportSetup, parseSetupFile, useSetupStore, type SavedSetup } from "../../state/setup";
import { Button, Card, CheckIcon, InfoIcon, Notice, PageTitle, cx } from "../ui";

export interface WizardStep {
  title: string;
  intro: string;
  /** field paths (prefixes) whose issues belong to this step */
  fields: string[];
  content: ReactNode;
}

/** Which errors to show: those of fields the user touched, and all of a step the user tried to leave. */
export function useWizard(stepFields: string[][]) {
  const [step, setStep] = useState(0);
  const [attempted, setAttempted] = useState<Set<number>>(() => new Set());
  const [touched, setTouched] = useState<Set<string>>(() => new Set());
  const fieldsRef = useRef(stepFields);
  fieldsRef.current = stepFields;
  const touch = useCallback((field: string) => {
    setTouched((s) => (s.has(field) ? s : new Set(s).add(field)));
  }, []);
  const attempt = useCallback((n: number) => setAttempted((s) => new Set(s).add(n)), []);
  const attemptAll = useCallback(() => setAttempted(new Set(fieldsRef.current.map((_, i) => i))), []);
  const show = (field: string): boolean => {
    if (touched.has(field)) return true;
    const i = fieldsRef.current.findIndex((fs) => fs.some((f) => field === f || field.startsWith(`${f}.`)));
    return i >= 0 && attempted.has(i);
  };
  const reset = useCallback(() => {
    setStep(0);
    setAttempted(new Set());
    setTouched(new Set());
  }, []);
  return { step, setStep, attempted, attempt, attemptAll, touch, show, reset };
}
export type Wizard = ReturnType<typeof useWizard>;

interface ShellProps {
  role: Role;
  wizard: Wizard;
  steps: WizardStep[];
  issues: Issue[];
  samples: SamplesResponse | null;
  onPreset: (id: string) => void;
  /** a complete setup from the current form, or null while it has errors */
  build: () => SavedSetup | null;
  onImport: (setup: SavedSetup) => void;
  onReset: () => void;
  /** after the setup was saved (e.g. drop the draft) */
  onSaved?: () => void;
  site: Site | null;
  message: string | null;
  setMessage: (m: string | null) => void;
}

export function WizardShell({ role, wizard, steps, issues, samples, onPreset, build, onImport, onReset, onSaved, site, message, setMessage }: ShellProps) {
  const { t, f } = useI18n();
  const store = useSetupStore();
  const navigate = useNavigate();
  const saved = store.get(role);
  const fileRef = useRef<HTMLInputElement>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const { step, setStep } = wizard;
  const current = steps[step] ?? steps[0];
  const stepIssues = current ? issuesFor(issues, current.fields) : [];
  const stepHasErrors = hasErrors(stepIssues) && wizard.attempted.has(step);
  const last = step === steps.length - 1;
  const notes = issues.filter((i) => i.level === "note");

  const errorStep = () => steps.findIndex((s) => hasErrors(issuesFor(issues, s.fields)));

  const next = () => {
    wizard.attempt(step);
    if (hasErrors(stepIssues)) return;
    setStep(step + 1);
  };
  const finish = () => {
    wizard.attemptAll();
    const bad = errorStep();
    if (bad >= 0) {
      setStep(bad);
      setMessage(t.setup.fixErrors);
      return;
    }
    const setup = build();
    if (!setup) return;
    store.save(setup);
    onSaved?.();
    navigate(rolePath(role, "tomorrow"));
  };
  const exportFile = () => {
    const setup = build();
    if (!setup) {
      wizard.attemptAll();
      setMessage(t.setup.fixErrors);
      return;
    }
    const slug = (setup.site.name || "anlage").toLowerCase().replace(/[^a-z0-9äöüß]+/gi, "_").replace(/^_|_$/g, "");
    downloadText(`${slug || "anlage"}_${role}.json`, exportSetup(setup), "application/json");
  };
  const importFile = async (file: File) => {
    const setup = parseSetupFile(await file.text(), role);
    if (!setup) {
      setMessage(t.setup.importFailed);
      return;
    }
    onImport(setup);
    setMessage(t.setup.imported);
  };

  const presetIds = samples ? Object.keys(samples).filter((id) => samples[id]?.role === role) : [];

  return (
    <div>
      <PageTitle
        title={role === "consumer" ? t.setup.titleConsumer : t.setup.titleChp}
        intro={saved ? t.setup.editing(saved.site.name) : t.setup.intro}
      />
      <nav aria-label={t.setup.stepNav} className="mb-5">
        <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {steps.map((s, i) => {
            const bad = wizard.attempted.has(i) && hasErrors(issuesFor(issues, s.fields));
            return (
              <li key={s.title}>
                <button
                  type="button"
                  onClick={() => setStep(i)}
                  aria-current={i === step ? "step" : undefined}
                  className={cx(
                    "flex w-full items-center gap-2 rounded-xl border px-3 py-2 text-left text-sm",
                    i === step ? "border-accent bg-accent-wash text-accent-strong" : "border-paper-line bg-white text-ink-soft hover:border-ink-faint",
                  )}
                >
                  <span
                    className={cx(
                      "flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold tabular-nums",
                      bad ? "bg-neg-soft text-neg-strong" : i === step ? "bg-accent text-white" : "bg-paper-sunk text-ink-soft",
                    )}
                  >
                    {f.num(i + 1)}
                  </span>
                  <span className="min-w-0 truncate font-medium">{s.title}</span>
                </button>
              </li>
            );
          })}
        </ol>
      </nav>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          {message && (
            <Notice tone={message === t.setup.importFailed || message === t.setup.fixErrors ? "warn" : "info"}>{message}</Notice>
          )}
          {current && (
            <Card>
              <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">{t.setup.stepOf(step + 1, steps.length)}</p>
              <h2 className="mt-1 text-xl font-semibold text-ink">{current.title}</h2>
              <p className="mt-1 text-ink-soft">{current.intro}</p>
              <div className="mt-6 space-y-6">{current.content}</div>
              {stepHasErrors && (
                <p role="alert" className="mt-6 text-sm font-medium text-neg-strong">
                  {t.setup.stepErrors}
                </p>
              )}
              <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t border-paper-line pt-5">
                <Button onClick={() => setStep(Math.max(0, step - 1))} disabled={step === 0}>
                  {t.common.back}
                </Button>
                <div className="flex flex-wrap gap-2">
                  {!last && (
                    <Button variant="primary" onClick={next}>
                      {t.common.next}
                    </Button>
                  )}
                  {(last || saved) && (
                    <Button variant={last ? "primary" : "secondary"} onClick={finish}>
                      {t.setup.finish}
                    </Button>
                  )}
                </div>
              </div>
            </Card>
          )}
        </div>

        <aside className="space-y-4">
          <Card>
            <h2 className="text-base font-semibold text-ink">{t.setup.plausibility}</h2>
            {notes.length ? (
              <ul className="mt-3 space-y-2" aria-live="polite">
                {notes.map((n, i) => (
                  <li key={`${n.code}-${i}`} className="flex items-start gap-2 rounded-lg bg-warn-soft px-3 py-2 text-sm text-warn">
                    <InfoIcon className="mt-0.5" />
                    <span>{issueText(n, t, f)}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="mt-3 flex items-center gap-2 text-sm text-good">
                <CheckIcon />
                {t.setup.allPlausible}
              </p>
            )}
          </Card>

          {presetIds.length > 0 && (
            <Card>
              <h2 className="text-base font-semibold text-ink">{t.setup.presetsTitle}</h2>
              <p className="mt-0.5 text-sm text-ink-muted">{t.setup.presetsHint}</p>
              <div className="mt-3 flex flex-wrap gap-2">
                {presetIds.map((id) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => onPreset(id)}
                    className="rounded-full border border-paper-line bg-paper px-3 py-1.5 text-sm font-medium text-ink-soft hover:border-accent hover:text-accent-strong"
                  >
                    {t.samples[id] ?? id}
                  </button>
                ))}
              </div>
            </Card>
          )}

          <Card>
            <p className="text-sm text-ink-muted">{t.setup.exportHint}</p>
            <div className="mt-3 flex flex-wrap gap-2">
              <Button onClick={exportFile}>{t.setup.exportJson}</Button>
              <Button onClick={() => fileRef.current?.click()}>{t.setup.importJson}</Button>
              <input
                ref={fileRef}
                type="file"
                accept="application/json,.json"
                className="hidden"
                data-testid="import-file"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void importFile(file);
                  e.target.value = "";
                }}
              />
            </div>
            <div className="mt-4 flex flex-wrap gap-2 border-t border-paper-line pt-4">
              <Button variant="ghost" onClick={onReset}>
                {t.setup.reset}
              </Button>
              {saved && (
                <Button
                  variant="ghost"
                  className="text-neg-strong hover:bg-neg-soft"
                  onClick={() => {
                    if (!confirmDelete) {
                      setConfirmDelete(true);
                      return;
                    }
                    store.clear(role);
                    setConfirmDelete(false);
                    onReset();
                    setMessage(t.setup.deleted);
                  }}
                >
                  {confirmDelete ? t.setup.deleteConfirm : t.setup.deleteSetup}
                </Button>
              )}
            </div>
          </Card>

          {site && (
            <details className="rounded-2xl border border-paper-line bg-white p-4 text-sm">
              <summary className="cursor-pointer font-medium text-ink-soft">{t.setup.previewTitle}</summary>
              <pre className="mt-3 max-h-96 overflow-auto rounded-lg bg-paper-sunk p-3 font-mono text-xs text-ink-soft" data-testid="site-json">
                {JSON.stringify(site, null, 2)}
              </pre>
            </details>
          )}
        </aside>
      </div>
    </div>
  );
}
