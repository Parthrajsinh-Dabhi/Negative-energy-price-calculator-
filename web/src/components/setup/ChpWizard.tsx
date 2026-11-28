/** CHP-operator setup: plant -> heat (store, demand, boiler) -> money (gas, CO2, KWKG, marketing) -> optional e-boiler. */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import type { HeatProfile, ReferencesResponse, SamplesResponse } from "../../api/types";
import { useI18n } from "../../i18n";
import { nowMs } from "../../lib/clock";
import { CITIES, STATES, hasErrors, issuesFor, type City } from "../../lib/setup/common";
import {
  chpFromSite,
  chpToSite,
  chpTypical,
  emptyChpForm,
  heatBasePeak,
  storeCapacityKwh,
  validateChp,
  type ChpForm,
  type ChpNumField,
} from "../../lib/setup/chp";
import { readJson, removeStorage, writeStorage } from "../../lib/storage";
import { cityForState, useSetupStore, type ChpSetup } from "../../state/setup";
import { Choice, FieldGrid, NumField, Section, SelectField, TextField, Toggle } from "./fields";
import { WizardShell, useWizard, type WizardStep } from "./WizardShell";

const DRAFT = "npe.draft.chp";
const PROFILES: HeatProfile[] = ["residential", "office", "process", "flat"];

export const CHP_STEP_FIELDS: string[][] = [
  ["name", "state", "city", "pElKw", "minLoadPct", "etaElPct", "etaThPct", "startCost", "minRunH", "minOffH", "maxStarts"],
  ["storeM3", "deltaT", "storeStartPct", "storeMinPct", "heatAnnualMwh", "heatBaseKw", "heatPeakKw", "boilerKw", "boilerEtaPct"],
  ["gasPrice", "co2Price", "surchargeCt", "hoursUsed", "siteLoadKw", "purchasePrice", "purchaseAdder", "marketerFee", "deadline"],
  ["eboilerKw", "eboilerEtaPct", "eboilerExtra"],
];

function initialForm(saved: ChpSetup | null): { form: ChpForm; presetId: string | null } {
  // an unsaved draft wins only over the setup it was started from (not over a newer save, e.g. a sample from Start)
  const draft = readJson<{ form: ChpForm; presetId: string | null; basedOn?: string | null }>(DRAFT);
  if (draft?.form && typeof draft.form.heatMode === "string" && (draft.basedOn ?? null) === (saved?.savedAt ?? null)) {
    return { form: draft.form, presetId: draft.presetId };
  }
  if (saved) return { form: saved.form ?? chpFromSite(saved.site, saved.city, saved.deadline), presetId: saved.sampleId };
  return { form: emptyChpForm(), presetId: null };
}

export function ChpWizard({ samples, refs }: { samples: SamplesResponse | null; refs: ReferencesResponse | null }) {
  const { t, f } = useI18n();
  const store = useSetupStore();
  const saved = store.get("chp") as ChpSetup | null;
  const [init] = useState(() => initialForm(saved));
  const [form, setForm] = useState<ChpForm>(init.form);
  const [preset, setPreset] = useState<{ id: string; json: string } | null>(() =>
    init.presetId ? { id: init.presetId, json: JSON.stringify(init.form) } : null,
  );
  const [message, setMessage] = useState<string | null>(null);
  const wizard = useWizard(CHP_STEP_FIELDS);
  const [now] = useState(nowMs);
  const issues = useMemo(() => validateChp(form, refs, now), [form, refs, now]);
  const site = useMemo(() => (hasErrors(issues) ? null : chpToSite(form, refs, now)), [form, issues, refs, now]);

  useEffect(() => {
    writeStorage(DRAFT, JSON.stringify({ form, presetId: preset?.id ?? null, basedOn: saved?.savedAt ?? null }));
  }, [form, preset, saved?.savedAt]);

  const update = (patch: Partial<ChpForm>) => setForm((x) => ({ ...x, ...patch }));
  const unmark = (keys: string[], key: string) => keys.filter((k) => k !== key);
  const setNum = (field: ChpNumField, v: number | null) => {
    wizard.touch(field);
    setForm((x) => ({ ...x, [field]: v, typicalUsed: unmark(x.typicalUsed, field) }));
  };
  const num = (
    field: ChpNumField,
    label: { label: string; hint: string },
    unit: string,
    opts: { optional?: boolean; typical?: boolean; digits?: number; extra?: ReactNode } = {},
  ) => {
    const typical = opts.typical === false ? null : chpTypical(form, field, refs, now);
    return (
      <NumField
        label={label.label}
        hint={label.hint || undefined}
        unit={unit}
        value={form[field]}
        onChange={(v) => setNum(field, v)}
        typical={typical}
        onTypical={
          typical === null
            ? undefined
            : () => setForm((x) => ({ ...x, [field]: typical, typicalUsed: [...unmark(x.typicalUsed, field), field] }))
        }
        usedTypical={form.typicalUsed.includes(field)}
        issues={issuesFor(issues, [field])}
        showErrors={wizard.show(field)}
        optional={opts.optional}
        digits={opts.digits}
        extra={opts.extra}
      />
    );
  };

  const F = t.setup.fields;
  const U = t.setup.units;
  const year = String(new Date(now).getUTCFullYear());
  const cap = refs?.kwkg_hours_cap[year] ?? 3300;
  const capacity = storeCapacityKwh(form);
  const basePeak = heatBasePeak(form);
  const refDate = (iso: string) => (/^\d{4}-\d{2}-\d{2}$/.test(iso) ? f.day(iso) : iso);
  const ttf = refs?.commodities.ttf;
  const co2Ref = refs?.commodities[form.co2Scheme === "eu_ets" ? "eua" : "nehs"];

  const stepPlant = (
    <>
      <FieldGrid>
        <TextField
          label={F.name.label}
          hint={F.name.hint}
          value={form.name}
          onChange={(v) => {
            wizard.touch("name");
            update({ name: v });
          }}
          issues={issuesFor(issues, ["name"])}
          showErrors={wizard.show("name")}
        />
        <SelectField
          label={F.state.label}
          hint={F.state.hint}
          value={form.state}
          options={STATES.map((s) => ({ value: s, label: t.states[s] ?? s }))}
          onChange={(v) => update({ state: v, city: cityForState(v) })}
        />
        <SelectField<City>
          label={F.city.label}
          hint={F.city.hint}
          value={form.city}
          options={CITIES.map((c) => ({ value: c, label: c }))}
          onChange={(v) => update({ city: v })}
        />
      </FieldGrid>
      <Section title={t.timeline.chp}>
        <FieldGrid cols={3}>
          {num("pElKw", F.pElKw, "kW", { typical: false })}
          {num("minLoadPct", F.minLoadPct, "%")}
          {num("etaElPct", F.etaElPct, "%", { digits: 1 })}
          {num("etaThPct", F.etaThPct, "%", { digits: 1 })}
          {num("startCost", F.chpStartCost, U.perStart)}
          {num("minRunH", F.minRunH, U.hours)}
          {num("minOffH", F.minOffH, U.hours)}
          {num("maxStarts", F.maxStarts, U.perDay, { optional: true })}
        </FieldGrid>
        <div className="mt-4">
          <Toggle label={F.initiallyOn.label} checked={form.initiallyOn} onChange={(v) => update({ initiallyOn: v })} />
        </div>
      </Section>
    </>
  );

  const stepHeat = (
    <>
      <Section title={t.timeline.storage}>
        <FieldGrid>
          {num("storeM3", F.storeM3, "m³", {
            extra:
              capacity !== null ? (
                <p className="mt-1 text-sm font-medium text-ink-soft">
                  {F.storeCapacity.label}: {t.setup.storeKwh(f.unit(capacity, "kWh"))}
                </p>
              ) : undefined,
          })}
          {num("deltaT", F.deltaT, "K")}
          {num("storeStartPct", F.storeStartPct, "%")}
          {num("storeMinPct", F.storeMinPct, "%")}
        </FieldGrid>
      </Section>
      <Section title={F.heatMode.label}>
        <Choice
          label={F.heatMode.label}
          value={form.heatMode}
          options={[
            { value: "kw", label: F.heatModeKw.label },
            { value: "annual", label: F.heatModeAnnual.label },
          ]}
          onChange={(heatMode) => update({ heatMode })}
        />
        <div className="mt-4">
          <FieldGrid>
            {form.heatMode === "kw" ? (
              <>
                {num("heatBaseKw", F.heatBaseKw, "kW")}
                {num("heatPeakKw", F.heatPeakKw, "kW")}
              </>
            ) : (
              num("heatAnnualMwh", F.heatAnnualMwh, "MWh", {
                typical: false,
                extra:
                  basePeak !== null ? (
                    <p className="mt-1 text-sm text-ink-soft">
                      {F.heatBaseKw.label}: {f.unit(basePeak[0], "kW")} · {F.heatPeakKw.label}: {f.unit(basePeak[1], "kW")}
                    </p>
                  ) : undefined,
              })
            )}
            <SelectField<HeatProfile>
              label={F.heatProfile.label}
              value={form.heatProfile}
              options={PROFILES.map((p) => ({ value: p, label: t.setup.profiles[p] ?? p }))}
              onChange={(heatProfile) => update({ heatProfile })}
            />
          </FieldGrid>
        </div>
      </Section>
      <Section title={t.timeline.boiler}>
        <FieldGrid>
          {num("boilerKw", F.boilerKw, "kW")}
          {num("boilerEtaPct", F.boilerEtaPct, "%")}
        </FieldGrid>
      </Section>
    </>
  );

  const stepMoney = (
    <>
      <Section title={t.money.rows.gas_chp ?? "Gas"}>
        <p className="mb-4 rounded-lg bg-accent-wash px-3 py-2 text-sm text-accent-strong">{t.setup.gasNote}</p>
        <FieldGrid>
          {num("gasPrice", F.gasPrice, U.eurMwh, {
            extra: ttf ? <p className="mt-1 text-xs text-ink-muted">{t.setup.gasWholesale(f.price(Number(ttf.value), 0), refDate(ttf.as_of))}</p> : undefined,
          })}
          <Choice
            label={F.gasBasis.label}
            hint={F.gasBasis.hint}
            value={form.gasBasis}
            options={[
              { value: "hs", label: F.gasBasisHs.label },
              { value: "hi", label: F.gasBasisHi.label },
            ]}
            onChange={(gasBasis) => update({ gasBasis })}
          />
        </FieldGrid>
      </Section>
      <Section title={t.money.rows.co2 ?? "CO₂"}>
        <FieldGrid>
          <Choice
            label={F.co2Scheme.label}
            hint={F.co2Scheme.hint}
            value={form.co2Scheme}
            options={[
              { value: "nehs", label: F.co2Nehs.label },
              { value: "eu_ets", label: F.co2Ets.label },
            ]}
            onChange={(co2Scheme) => setForm((x) => ({ ...x, co2Scheme, co2Price: null, typicalUsed: unmark(x.typicalUsed, "co2Price") }))}
          />
          <div className="space-y-3">
            <Toggle label={F.co2Included.label} checked={form.co2Included} onChange={(v) => update({ co2Included: v })} />
            {!form.co2Included &&
              num("co2Price", F.co2Price, U.eurT, {
                extra: co2Ref ? <p className="mt-1 text-xs text-ink-muted">{t.setup.co2Ref(f.unit(Number(co2Ref.value), "€/t"), refDate(co2Ref.as_of))}</p> : undefined,
              })}
          </div>
        </FieldGrid>
      </Section>
      <Section title={t.money.rows.subsidy ?? "KWK"}>
        <Toggle label={F.kwkgEnabled.label} checked={form.kwkgEnabled} onChange={(v) => update({ kwkgEnabled: v })} />
        {form.kwkgEnabled && (
          <div className="mt-4 space-y-4">
            <FieldGrid>
              {num("surchargeCt", F.surchargeCt, U.ctKwh)}
              {num("hoursUsed", F.hoursUsed, U.hours, {
                extra: (
                  <p className="mt-1 text-xs text-ink-muted">
                    {t.setup.kwkgCap(f.num(cap), year)} {t.setup.kwkgTypical}
                  </p>
                ),
              })}
            </FieldGrid>
            <Choice
              label={F.appliesTo.label}
              value={form.appliesTo}
              options={[
                { value: "feed_in", label: F.appliesFeedIn.label },
                { value: "all", label: F.appliesAll.label },
              ]}
              onChange={(appliesTo) => update({ appliesTo })}
            />
          </div>
        )}
      </Section>
      <Section title={t.money.rows.power_revenue ?? ""}>
        <Choice
          label={F.marketingMode.label}
          value={form.marketingMode}
          options={[
            { value: "feed_in", label: F.modeFeedIn.label },
            { value: "self_consumption", label: F.modeSelf.label },
          ]}
          onChange={(marketingMode) => update({ marketingMode })}
        />
        {form.marketingMode === "self_consumption" && (
          <div className="mt-4 space-y-4">
            <Choice
              label={F.metering.label}
              value={form.metering}
              options={[
                { value: "net", label: F.meteringNet.label },
                { value: "full_feed_in", label: F.meteringFull.label },
              ]}
              onChange={(metering) => update({ metering })}
            />
            <Choice
              label={F.purchaseMode.label}
              value={form.purchaseMode}
              options={[
                { value: "spot_plus", label: F.purchaseSpot.label },
                { value: "fixed", label: F.purchaseFixed.label },
              ]}
              onChange={(purchaseMode) => update({ purchaseMode })}
            />
          </div>
        )}
        <div className="mt-4">
          <FieldGrid>
            {form.marketingMode === "self_consumption" && (
              <>
                {num("siteLoadKw", F.siteLoadKw, "kW", { typical: false })}
                {form.purchaseMode === "fixed"
                  ? num("purchasePrice", F.purchasePrice, U.eurMwh)
                  : num("purchaseAdder", F.purchaseAdder, U.eurMwh)}
              </>
            )}
            {num("marketerFee", F.marketerFee, U.eurMwh)}
            <div>
              <label htmlFor="chp-deadline" className="block text-sm font-medium text-ink">
                {F.deadline.label}
              </label>
              <input
                id="chp-deadline"
                type="time"
                step={900}
                value={form.deadline}
                onChange={(e) => update({ deadline: /^\d{2}:\d{2}/.test(e.target.value) ? e.target.value.slice(0, 5) : form.deadline })}
                className="input mt-1 w-40"
              />
              <p className="mt-1 text-xs text-ink-muted">{F.deadline.hint}</p>
            </div>
          </FieldGrid>
        </div>
      </Section>
    </>
  );

  const stepEboiler = (
    <>
      <Toggle label={F.eboilerEnabled.label} hint={t.setup.noOptional} checked={form.eboilerEnabled} onChange={(v) => update({ eboilerEnabled: v })} />
      {form.eboilerEnabled && (
        <FieldGrid>
          {num("eboilerKw", F.eboilerKw, "kW")}
          {num("eboilerEtaPct", F.eboilerEtaPct, "%")}
          {num("eboilerExtra", F.eboilerExtra, U.eurMwh)}
        </FieldGrid>
      )}
    </>
  );

  const names = t.setup.steps.chp;
  const intro = t.setup.stepIntro;
  const steps: WizardStep[] = [
    { title: names[0] ?? "", intro: intro.plant, fields: CHP_STEP_FIELDS[0] ?? [], content: stepPlant },
    { title: names[1] ?? "", intro: intro.heat, fields: CHP_STEP_FIELDS[1] ?? [], content: stepHeat },
    { title: names[2] ?? "", intro: intro.money, fields: CHP_STEP_FIELDS[2] ?? [], content: stepMoney },
    { title: names[3] ?? "", intro: intro.eboiler, fields: CHP_STEP_FIELDS[3] ?? [], content: stepEboiler },
  ];

  const build = (): ChpSetup | null => {
    if (hasErrors(issues)) return null;
    const unchangedPreset = preset !== null && preset.json === JSON.stringify(form);
    return {
      role: "chp",
      site: chpToSite(form, refs, now),
      form,
      sampleId: unchangedPreset ? preset.id : null,
      city: form.city,
      deadline: form.deadline,
      savedAt: new Date().toISOString(),
    };
  };

  return (
    <WizardShell
      role="chp"
      wizard={wizard}
      steps={steps}
      issues={issues}
      samples={samples}
      site={site}
      message={message}
      setMessage={setMessage}
      build={build}
      onSaved={() => removeStorage(DRAFT)}
      onPreset={(id) => {
        const entry = samples?.[id];
        if (!entry || entry.site.role !== "chp") return;
        const next = chpFromSite(entry.site, cityForState(entry.site.state), form.deadline);
        setForm(next);
        setPreset({ id, json: JSON.stringify(next) });
        wizard.reset();
        setMessage(t.setup.presetLoaded(t.samples[id] ?? entry.label_de));
      }}
      onImport={(setup) => {
        if (setup.role !== "chp") return;
        setForm(setup.form ?? chpFromSite(setup.site, setup.city, setup.deadline));
        setPreset(null);
        wizard.reset();
      }}
      onReset={() => {
        removeStorage(DRAFT);
        setForm(emptyChpForm());
        setPreset(null);
        wizard.reset();
        setMessage(null);
      }}
    />
  );
}
