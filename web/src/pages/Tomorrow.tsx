/** Morgen / Tomorrow: the answer card, the timeline, the money, the blocks and (CHP) the KWKG tracker. */
import { api } from "../api/client";
import type { PlanResponse, Role, Site } from "../api/types";
import { AnswerCard } from "../components/AnswerCard";
import { AssumptionsTable } from "../components/Assumptions";
import { BlocksList } from "../components/BlocksList";
import { KwkTracker } from "../components/KwkTracker";
import { MoneyTable } from "../components/MoneyTable";
import { NoSetup } from "../components/NoSetup";
import { Timeline } from "../components/Timeline";
import { Button, Card, CardTitle, ErrorBox, Loading, Notice } from "../components/ui";
import { useI18n } from "../i18n";
import { downloadText, fahrplanCsv, fahrplanFilename } from "../lib/csv";
import { MOCK_PLAN_SAMPLE, isMockMode } from "../lib/mode";
import { dayHasForecast, planDays } from "../lib/plan";
import { useApi } from "../lib/useApi";
import { useSetupStore, type SavedSetup } from "../state/setup";
import { userSetKeys } from "../lib/setup/userSet";

/** In demo mode the plan is always the sample's, so formulas use the sample site too. */
function useDisplaySite(role: Role, setup: SavedSetup | null): Site | null {
  const mock = isMockMode();
  const samples = useApi(mock ? "samples" : null, (signal) => api.samples({ signal }));
  if (!mock) return setup?.site ?? null;
  return samples.data?.[MOCK_PLAN_SAMPLE[role]]?.site ?? null;
}

function PlanView({ plan, site, setup, onReload }: { plan: PlanResponse; site: Site | null; setup: SavedSetup; onReload: () => void }) {
  const { t, f, lang } = useI18n();
  const first = planDays(plan)[0];
  const pending = first !== undefined && dayHasForecast(plan, first);
  const notes = [...plan.violations, ...(lang === "de" && plan.warnings_de ? plan.warnings_de : plan.warnings)];
  const exportCsv = () => downloadText(fahrplanFilename(plan, t), fahrplanCsv(plan, site, t, lang));
  return (
    <div className="space-y-6">
      {isMockMode() && setup.sampleId !== MOCK_PLAN_SAMPLE[plan.role] && <Notice>{t.tomorrow.demoSite}</Notice>}
      {pending && <Notice tone="warn">{t.tomorrow.pricesPending}</Notice>}
      <AnswerCard plan={plan} site={site} deadline={setup.role === "chp" ? setup.deadline : null} onExport={exportCsv} />
      <Timeline plan={plan} site={site} />
      <div className="grid gap-6 lg:grid-cols-5">
        <div className="lg:col-span-3">
          <MoneyTable plan={plan} site={site} />
        </div>
        <div className="space-y-6 lg:col-span-2">
          <BlocksList plan={plan} site={site} />
          {plan.chp?.subsidy && <KwkTracker subsidy={plan.chp.subsidy} />}
        </div>
      </div>
      <Card>
        <CardTitle
          hint={t.tomorrow.horizon(
            `${f.dateShort(plan.horizon.start)} ${f.time(plan.horizon.start)}`,
            `${f.dateShort(plan.horizon.end)} ${f.time(plan.horizon.end)}`,
          )}
          right={
            <Button variant="ghost" onClick={onReload}>
              {t.tomorrow.refresh}
            </Button>
          }
        >
          {t.tomorrow.assumptionsTitle}
        </CardTitle>
        <AssumptionsTable items={plan.assumptions} />
        <p className="mt-3 text-xs text-ink-muted">
          {t.trust.freshnessSource.prices}, CC BY 4.0, {t.tomorrow.solved(f.num(plan.solve_seconds, 1))}
        </p>
        {notes.length > 0 && (
          <details className="mt-4 text-sm">
            <summary className="cursor-pointer font-medium text-ink-soft">{t.tomorrow.notesTitle}</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5 text-ink-muted">
              {notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          </details>
        )}
      </Card>
    </div>
  );
}

export function Tomorrow({ role }: { role: Role }) {
  const { t } = useI18n();
  const setup = useSetupStore().get(role);
  const site = useDisplaySite(role, setup);
  const key = setup ? `${role}|${setup.savedAt}` : null;
  const { data, error, loading, reload } = useApi(key, (signal) =>
    setup
      ? api.plan({ site: setup.site, day: "next", use_forecast: true, city: setup.city, user_set: userSetKeys(setup) }, { signal })
      : Promise.reject(new Error("no setup")),
  );
  if (!setup) return <NoSetup role={role} />;
  if (loading) return <Loading title={t.tomorrow.loading} hint={t.tomorrow.loadingHint} />;
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data) return null;
  return <PlanView plan={data} site={site} setup={setup} onReload={reload} />;
}
