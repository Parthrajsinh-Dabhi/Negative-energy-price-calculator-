/** Energy-manager setup: site -> tariff -> flexible plants -> optional battery. */
import { useEffect, useMemo, useState } from "react";
import type { BufferKind, SamplesResponse } from "../../api/types";
import { useI18n } from "../../i18n";
import { CITIES, STATES, hasErrors, issuesFor, type City } from "../../lib/setup/common";
import {
  ASSET_PRESETS,
  assetTypical,
  consumerFromSite,
  consumerToSite,
  consumerTypical,
  emptyConsumerForm,
  newAsset,
  validateConsumer,
  type AssetForm,
  type AssetNumField,
  type ConsumerForm,
  type ConsumerNumField,
} from "../../lib/setup/consumer";
import { readJson, removeStorage, writeStorage } from "../../lib/storage";
import { cityForState, useSetupStore, type ConsumerSetup } from "../../state/setup";
import { Button } from "../ui";
import { Choice, FieldGrid, HoursField, IssueList, NumField, Section, SelectField, TextField, Toggle } from "./fields";
import { WizardShell, useWizard, type WizardStep } from "./WizardShell";

const DRAFT = "npe.draft.consumer";
const KINDS: BufferKind[] = ["mill", "cold_store", "tank", "ev_fleet", "other"];

export const CONSUMER_STEP_FIELDS: string[][] = [
  ["name", "state", "city", "baseNightKw", "baseDayKw"],
  ["spotSharePct", "fixedPrice", "gridFee", "levies", "capacityCharge", "currentPeakKw", "hlMonths", "hlMaxKw"],
  ["assets"],
  ["batteryKwh", "batteryKw", "batteryStartPct", "batteryMinPct", "batteryCycles"],
];

function initialForm(saved: ConsumerSetup | null): { form: ConsumerForm; presetId: string | null } {
  // an unsaved draft wins only over the setup it was started from (not over a newer save, e.g. a sample from Start)
  const draft = readJson<{ form: ConsumerForm; presetId: string | null; basedOn?: string | null }>(DRAFT);
  if (draft?.form && Array.isArray(draft.form.assets) && (draft.basedOn ?? null) === (saved?.savedAt ?? null)) {
    return { form: draft.form, presetId: draft.presetId };
  }
  if (saved) return { form: saved.form ?? consumerFromSite(saved.site, saved.city), presetId: saved.sampleId };
  return { form: emptyConsumerForm(), presetId: null };
}

export function ConsumerWizard({ samples }: { samples: SamplesResponse | null }) {
  const { t } = useI18n();
  const store = useSetupStore();
  const saved = store.get("consumer") as ConsumerSetup | null;
  const [init] = useState(() => initialForm(saved));
  const [form, setForm] = useState<ConsumerForm>(init.form);
  const [preset, setPreset] = useState<{ id: string; json: string } | null>(() =>
    init.presetId ? { id: init.presetId, json: JSON.stringify(init.form) } : null,
  );
  const [message, setMessage] = useState<string | null>(null);
  const wizard = useWizard(CONSUMER_STEP_FIELDS);
  const issues = useMemo(() => validateConsumer(form), [form]);
  const site = useMemo(() => (hasErrors(issues) ? null : consumerToSite(form)), [form, issues]);

  useEffect(() => {
    writeStorage(DRAFT, JSON.stringify({ form, presetId: preset?.id ?? null, basedOn: saved?.savedAt ?? null }));
  }, [form, preset, saved?.savedAt]);

  const update = (patch: Partial<ConsumerForm>) => setForm((f) => ({ ...f, ...patch }));
  const used = (key: string) => form.typicalUsed.includes(key);
  const unmark = (keys: string[], key: string) => keys.filter((k) => k !== key);

  const setNum = (field: ConsumerNumField, v: number | null) => {
    wizard.touch(field);
    setForm((f) => ({ ...f, [field]: v, typicalUsed: unmark(f.typicalUsed, field) }));
  };
  const takeTypical = (field: ConsumerNumField) => {
    const v = consumerTypical(form, field);
    if (v === null) return;
    setForm((f) => ({ ...f, [field]: v, typicalUsed: [...unmark(f.typicalUsed, field), field] }));
  };
  const num = (field: ConsumerNumField, label: { label: string; hint: string }, unit: string, opts: { optional?: boolean; typical?: boolean; digits?: number } = {}) => (
    <NumField
      label={label.label}
      hint={label.hint || undefined}
      unit={unit}
      value={form[field]}
      onChange={(v) => setNum(field, v)}
      typical={opts.typical === false ? null : consumerTypical(form, field)}
      onTypical={opts.typical === false ? undefined : () => takeTypical(field)}
      usedTypical={used(field)}
      issues={issuesFor(issues, [field])}
      showErrors={wizard.show(field)}
      optional={opts.optional}
      digits={opts.digits}
    />
  );

  const setAsset = (i: number, patch: Partial<AssetForm>, touchedField?: string) => {
    if (touchedField) wizard.touch(`assets.${i}.${touchedField}`);
    setForm((f) => ({
      ...f,
      assets: f.assets.map((a, k) => (k === i ? { ...a, ...patch } : a)),
      typicalUsed: touchedField ? unmark(f.typicalUsed, `assets.${i}.${touchedField}`) : f.typicalUsed,
    }));
  };
  const assetNum = (i: number, a: AssetForm, field: AssetNumField, label: { label: string; hint: string }, unit: string, optional = false) => {
    const path = `assets.${i}.${field}`;
    return (
      <NumField
        label={label.label}
        hint={label.hint || undefined}
        unit={unit}
        value={a[field]}
        onChange={(v) => setAsset(i, { [field]: v } as Partial<AssetForm>, field)}
        typical={assetTypical(a, field)}
        onTypical={() => {
          const v = assetTypical(a, field);
          setForm((f) => ({
            ...f,
            assets: f.assets.map((x, k) => (k === i ? { ...x, [field]: v } : x)),
            typicalUsed: [...unmark(f.typicalUsed, path), path],
          }));
        }}
        usedTypical={used(path)}
        issues={issuesFor(issues, [path])}
        showErrors={wizard.show(path)}
        optional={optional}
      />
    );
  };

  const F = t.setup.fields;
  const U = t.setup.units;

  const stepSite = (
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
      <Section>
        <FieldGrid>
          {num("baseNightKw", F.baseNightKw, "kW", { typical: false })}
          {num("baseDayKw", F.baseDayKw, "kW", { optional: true })}
          <HoursField
            label={F.dayShift.label}
            hint={F.dayShift.hint}
            from={form.dayFrom}
            to={form.dayTo}
            onChange={(dayFrom, dayTo) => update({ dayFrom, dayTo })}
          />
        </FieldGrid>
      </Section>
    </>
  );

  const stepTariff = (
    <>
      <FieldGrid>
        {num("spotSharePct", F.spotSharePct, "%")}
        {(form.spotSharePct ?? 100) < 100 && num("fixedPrice", F.fixedPrice, U.eurMwh)}
        {num("gridFee", F.gridFee, U.eurMwh)}
        {num("levies", F.levies, U.eurMwh)}
        {num("capacityCharge", F.capacityCharge, U.perKwYear)}
        {num("currentPeakKw", F.currentPeakKw, "kW")}
      </FieldGrid>
      <Section title={F.hlEnabled.label}>
        <Toggle label={F.hlEnabled.label} checked={form.hlEnabled} onChange={(v) => update({ hlEnabled: v })} />
        {form.hlEnabled && (
          <div className="mt-4 space-y-4">
            <fieldset>
              <legend className="text-sm font-medium text-ink">{F.hlMonths.label}</legend>
              <div className="mt-1 flex flex-wrap gap-1.5">
                {t.setup.months.map((m, k) => {
                  const month = k + 1;
                  const on = form.hlMonths.includes(month);
                  return (
                    <label
                      key={m}
                      className={
                        on
                          ? "cursor-pointer rounded-md border border-accent bg-accent-wash px-2.5 py-1 text-sm font-semibold text-accent-strong"
                          : "cursor-pointer rounded-md border border-paper-line bg-white px-2.5 py-1 text-sm text-ink-soft"
                      }
                    >
                      <input
                        type="checkbox"
                        className="sr-only"
                        checked={on}
                        onChange={() =>
                          update({ hlMonths: on ? form.hlMonths.filter((x) => x !== month) : [...form.hlMonths, month].sort((a, b) => a - b) })
                        }
                      />
                      {m}
                    </label>
                  );
                })}
              </div>
            </fieldset>
            <FieldGrid>
              <HoursField label={F.hlWindow.label} hint={F.hlWindow.hint} from={form.hlFrom} to={form.hlTo} onChange={(hlFrom, hlTo) => update({ hlFrom, hlTo })} />
              {num("hlMaxKw", F.hlMaxKw, "kW", { typical: false })}
            </FieldGrid>
          </div>
        )}
      </Section>
    </>
  );

  const addAsset = (kind: BufferKind) =>
    setForm((f) => ({ ...f, assets: [...f.assets, newAsset(kind, `${t.setup.kinds[kind] ?? kind} ${f.assets.length + 1}`, f.assets)] }));

  const stepAssets = (
    <>
      <div>
        <p className="text-sm font-medium text-ink">{F.assetKind.label}</p>
        <div className="mt-2 flex flex-wrap gap-2">
          {KINDS.map((k) => (
            <Button key={k} onClick={() => addAsset(k)}>
              + {t.setup.kinds[k]}
            </Button>
          ))}
        </div>
        {!form.assets.length && <p className="mt-3 text-sm text-ink-muted">{t.setup.noAssets}</p>}
        {wizard.show("assets") &&
          issuesFor(issues, ["assets"])
            .filter((i) => i.field === "assets")
            .map((i) => (
              <p key={i.code} className="mt-2 text-sm text-neg-strong">
                {t.issues.noAssets}
              </p>
            ))}
      </div>
      {form.assets.map((a, i) => (
        <div key={a.id} className="rounded-xl border border-paper-line bg-paper/60 p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm font-semibold uppercase tracking-wide text-accent">
              {t.setup.assetN(i + 1)} · {t.setup.kinds[a.kind]}
            </p>
            <Button variant="ghost" onClick={() => setForm((f) => ({ ...f, assets: f.assets.filter((_, k) => k !== i) }))}>
              {t.common.remove}
            </Button>
          </div>
          <div className="mt-4 space-y-5">
            <FieldGrid>
              <TextField
                label={F.assetName.label}
                value={a.name}
                onChange={(v) => setAsset(i, { name: v, nameDe: null }, "name")}
                issues={issuesFor(issues, [`assets.${i}.name`])}
                showErrors={wizard.show(`assets.${i}.name`)}
              />
              <SelectField<BufferKind>
                label={F.assetKind.label}
                value={a.kind}
                options={KINDS.map((k) => ({ value: k, label: t.setup.kinds[k] ?? k }))}
                onChange={(kind) => setAsset(i, { ...ASSET_PRESETS[kind], id: a.id, name: a.name, nameDe: a.nameDe ?? null })}
              />
              {assetNum(i, a, "powerKw", F.powerKw, "kW")}
              <div className="space-y-3">
                <Toggle label={F.modulating.label} checked={a.modulating} onChange={(v) => setAsset(i, { modulating: v, minKw: v ? (a.minKw ?? 0) : null })} />
                {a.modulating && assetNum(i, a, "minKw", F.minKw, "kW")}
              </div>
            </FieldGrid>
            <Section title={t.guarantee.bufferNoun[a.kind] ?? F.unit.label}>
              <FieldGrid cols={3}>
                <TextField
                  label={F.unit.label}
                  hint={F.unit.hint}
                  value={a.unit}
                  onChange={(v) => setAsset(i, { unit: v }, "unit")}
                  issues={issuesFor(issues, [`assets.${i}.unit`])}
                  showErrors={wizard.show(`assets.${i}.unit`)}
                />
                {assetNum(i, a, "kwhPerUnit", F.kwhPerUnit, t.setup.perUnit(a.unit || "…"))}
                {assetNum(i, a, "drainPerH", F.drainPerH, t.setup.perHour(a.unit || "…"))}
                {assetNum(i, a, "levelMin", F.levelMin, a.unit)}
                {assetNum(i, a, "levelMax", F.levelMax, a.unit)}
                {assetNum(i, a, "levelStart", F.levelStart, a.unit)}
              </FieldGrid>
              <div className="mt-4 space-y-3">
                <Toggle label={F.drainWindowEnabled.label} checked={a.drainWindowEnabled} onChange={(v) => setAsset(i, { drainWindowEnabled: v })} />
                {a.drainWindowEnabled && (
                  <FieldGrid>
                    <HoursField
                      label={F.drainWindow.label}
                      hint={F.drainWindow.hint}
                      from={a.drainFrom}
                      to={a.drainTo}
                      onChange={(drainFrom, drainTo) => setAsset(i, { drainFrom, drainTo })}
                    />
                    {assetNum(i, a, "drainWindowPerH", F.drainWindowPerH, t.setup.perHour(a.unit || "…"))}
                  </FieldGrid>
                )}
              </div>
            </Section>
            <Section title={F.usualMode.label}>
              <Choice
                label={F.usualMode.label}
                value={a.usualMode}
                options={[
                  { value: "fixed_hours", label: F.usualFixed.label },
                  { value: "thermostat", label: F.usualThermostat.label },
                ]}
                onChange={(usualMode) =>
                  setAsset(i, {
                    usualMode,
                    thermoOn: usualMode === "thermostat" ? (a.thermoOn ?? ASSET_PRESETS[a.kind].thermoOn ?? a.levelMin) : a.thermoOn,
                    thermoOff: usualMode === "thermostat" ? (a.thermoOff ?? ASSET_PRESETS[a.kind].thermoOff ?? a.levelMax) : a.thermoOff,
                  })
                }
              />
              <div className="mt-4">
                {a.usualMode === "fixed_hours" ? (
                  <HoursField
                    label={F.usualHours.label}
                    hint={F.usualHours.hint}
                    from={a.usualFrom}
                    to={a.usualTo}
                    onChange={(usualFrom, usualTo) => setAsset(i, { usualFrom, usualTo })}
                  />
                ) : (
                  <FieldGrid>
                    {assetNum(i, a, "thermoOn", F.thermoOn, a.unit)}
                    {assetNum(i, a, "thermoOff", F.thermoOff, a.unit)}
                  </FieldGrid>
                )}
                <IssueList issues={issuesFor(issues, [`assets.${i}.usualTo`])} showErrors={false} />
              </div>
            </Section>
            <Section>
              <FieldGrid cols={3}>
                {assetNum(i, a, "minRunH", F.minRunH, U.hours)}
                {assetNum(i, a, "minOffH", F.minOffH, U.hours)}
                {assetNum(i, a, "maxStarts", F.maxStarts, U.perDay, true)}
                {assetNum(i, a, "startCost", F.startCost, U.perStart, true)}
              </FieldGrid>
              <div className="mt-4 space-y-3">
                <Toggle label={F.availEnabled.label} hint={F.availEnabled.hint} checked={a.availEnabled} onChange={(v) => setAsset(i, { availEnabled: v })} />
                {a.availEnabled && (
                  <HoursField
                    label={F.availWindow.label}
                    hint={F.availWindow.hint}
                    from={a.availFrom}
                    to={a.availTo}
                    onChange={(availFrom, availTo) => setAsset(i, { availFrom, availTo })}
                  />
                )}
              </div>
            </Section>
          </div>
        </div>
      ))}
    </>
  );

  const stepBattery = (
    <>
      <Toggle label={F.batteryEnabled.label} hint={t.setup.noOptional} checked={form.batteryEnabled} onChange={(v) => update({ batteryEnabled: v })} />
      {form.batteryEnabled && (
        <FieldGrid>
          {num("batteryKwh", F.batteryKwh, "kWh", { typical: false })}
          {num("batteryKw", F.batteryKw, "kW", { typical: false })}
          {num("batteryStartPct", F.batteryStartPct, "%")}
          {num("batteryMinPct", F.batteryMinPct, "%")}
          {num("batteryCycles", F.batteryCycles, U.perDay, { optional: true })}
        </FieldGrid>
      )}
    </>
  );

  const names = t.setup.steps.consumer;
  const intro = t.setup.stepIntro;
  const steps: WizardStep[] = [
    { title: names[0] ?? "", intro: intro.site, fields: CONSUMER_STEP_FIELDS[0] ?? [], content: stepSite },
    { title: names[1] ?? "", intro: intro.tariff, fields: CONSUMER_STEP_FIELDS[1] ?? [], content: stepTariff },
    { title: names[2] ?? "", intro: intro.assets, fields: CONSUMER_STEP_FIELDS[2] ?? [], content: stepAssets },
    { title: names[3] ?? "", intro: intro.battery, fields: CONSUMER_STEP_FIELDS[3] ?? [], content: stepBattery },
  ];

  const build = (): ConsumerSetup | null => {
    if (hasErrors(issues)) return null;
    const unchangedPreset = preset !== null && preset.json === JSON.stringify(form);
    return {
      role: "consumer",
      site: consumerToSite(form),
      form,
      sampleId: unchangedPreset ? preset.id : null,
      city: form.city,
      savedAt: new Date().toISOString(),
    };
  };

  const reset = () => {
    removeStorage(DRAFT);
    setForm(emptyConsumerForm());
    setPreset(null);
    wizard.reset();
    setMessage(null);
  };

  return (
    <WizardShell
      role="consumer"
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
        if (!entry || entry.site.role !== "consumer") return;
        const next = consumerFromSite(entry.site, cityForState(entry.site.state));
        setForm(next);
        setPreset({ id, json: JSON.stringify(next) });
        wizard.reset();
        setMessage(t.setup.presetLoaded(t.samples[id] ?? entry.label_de));
      }}
      onImport={(setup) => {
        if (setup.role !== "consumer") return;
        setForm(setup.form ?? consumerFromSite(setup.site, setup.city));
        setPreset(null);
        wizard.reset();
      }}
      onReset={reset}
    />
  );
}
