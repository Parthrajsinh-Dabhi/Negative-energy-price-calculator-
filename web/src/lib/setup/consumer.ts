/**
 * Energy-manager setup: the wizard's form (plain units the user knows), typical values, validation with
 * plausibility notes, and conversion to/from the engine's ConsumerSite (core/models.py).
 */
import type { BufferKind, BufferedLoad, ConsumerSite, DailyValue, Hours } from "../../api/types";
import { Checker, hoursToSteps, round, stepsToHours, windowHours, type City, type Issue } from "./common";

export interface AssetForm {
  /** engine asset id (pattern ^[a-z0-9_]+$), stable across edits */
  id: string;
  kind: BufferKind;
  name: string;
  /** German display name kept from a template / imported site; cleared when the user renames the asset */
  nameDe?: string | null;
  powerKw: number | null;
  modulating: boolean;
  minKw: number | null;
  unit: string;
  /** kWh of electricity per buffer unit (fill_per_kwh = 1 / kwhPerUnit) */
  kwhPerUnit: number | null;
  drainPerH: number | null;
  drainWindowEnabled: boolean;
  drainFrom: number;
  drainTo: number;
  drainWindowPerH: number | null;
  levelStart: number | null;
  levelMin: number | null;
  levelMax: number | null;
  usualMode: "fixed_hours" | "thermostat";
  usualFrom: number;
  usualTo: number;
  thermoOn: number | null;
  thermoOff: number | null;
  minRunH: number | null;
  minOffH: number | null;
  maxStarts: number | null;
  availEnabled: boolean;
  availFrom: number;
  availTo: number;
  startCost: number | null;
}

export interface ConsumerForm {
  name: string;
  state: string;
  city: City;
  baseNightKw: number | null;
  baseDayKw: number | null;
  dayFrom: number;
  dayTo: number;
  spotSharePct: number | null;
  fixedPrice: number | null;
  gridFee: number | null;
  levies: number | null;
  capacityCharge: number | null;
  currentPeakKw: number | null;
  hlEnabled: boolean;
  hlMonths: number[];
  hlFrom: number;
  hlTo: number;
  hlMaxKw: number | null;
  assets: AssetForm[];
  batteryEnabled: boolean;
  batteryKwh: number | null;
  batteryKw: number | null;
  batteryStartPct: number | null;
  batteryMinPct: number | null;
  batteryCycles: number | null;
  /** fields filled with "I don't know" -> typical value */
  typicalUsed: string[];
}

export type ConsumerNumField = {
  [K in keyof ConsumerForm]: ConsumerForm[K] extends number | null ? K : never;
}[keyof ConsumerForm];
export type AssetNumField = { [K in keyof AssetForm]-?: AssetForm[K] extends number | null ? K : never }[keyof AssetForm];

/** Typical values of the site and tariff fields (German Mittelstand, MV grid, 2026). */
export const CONSUMER_TYPICAL: Partial<Record<ConsumerNumField, number>> = {
  spotSharePct: 100,
  fixedPrice: 95,
  gridFee: 25,
  levies: 30,
  capacityCharge: 100,
  batteryStartPct: 50,
  batteryMinPct: 10,
  batteryCycles: 1,
};

type AssetPreset = Omit<AssetForm, "id" | "name">;

/** Presets per plant type: typical sizes and the way such plants usually run. */
export const ASSET_PRESETS: Record<BufferKind, AssetPreset> = {
  mill: {
    kind: "mill", powerKw: 2000, modulating: false, minKw: null, unit: "t", kwhPerUnit: 20, drainPerH: 60,
    drainWindowEnabled: false, drainFrom: 6, drainTo: 22, drainWindowPerH: null, levelStart: 600, levelMin: 150,
    levelMax: 1400, usualMode: "fixed_hours", usualFrom: 6, usualTo: 22, thermoOn: null, thermoOff: null, minRunH: 2,
    minOffH: 1, maxStarts: 3, availEnabled: false, availFrom: 0, availTo: 24, startCost: 80,
  },
  cold_store: {
    kind: "cold_store", powerKw: 400, modulating: true, minKw: 100, unit: "kWh_th", kwhPerUnit: 0.4, drainPerH: 450,
    drainWindowEnabled: true, drainFrom: 6, drainTo: 22, drainWindowPerH: 600, levelStart: 3000, levelMin: 0,
    levelMax: 6000, usualMode: "thermostat", usualFrom: 0, usualTo: 24, thermoOn: 1500, thermoOff: 5000, minRunH: 0.5,
    minOffH: 0.5, maxStarts: null, availEnabled: false, availFrom: 0, availTo: 24, startCost: 0,
  },
  tank: {
    kind: "tank", powerKw: 150, modulating: false, minKw: null, unit: "m³", kwhPerUnit: 0.5, drainPerH: 200,
    drainWindowEnabled: false, drainFrom: 6, drainTo: 22, drainWindowPerH: null, levelStart: 1500, levelMin: 300,
    levelMax: 2500, usualMode: "thermostat", usualFrom: 0, usualTo: 24, thermoOn: 800, thermoOff: 2200, minRunH: 1,
    minOffH: 0.5, maxStarts: 6, availEnabled: false, availFrom: 0, availTo: 24, startCost: 5,
  },
  ev_fleet: {
    kind: "ev_fleet", powerKw: 600, modulating: true, minKw: 30, unit: "kWh", kwhPerUnit: 1.064, drainPerH: 0,
    drainWindowEnabled: true, drainFrom: 7, drainTo: 17, drainWindowPerH: 240, levelStart: 3100, levelMin: 450,
    levelMax: 3300, usualMode: "fixed_hours", usualFrom: 18, usualTo: 22.25, thermoOn: null, thermoOff: null,
    minRunH: 0.25, minOffH: 0.25, maxStarts: null, availEnabled: true, availFrom: 18, availTo: 6, startCost: 0,
  },
  other: {
    kind: "other", powerKw: 100, modulating: false, minKw: null, unit: "kWh", kwhPerUnit: 1, drainPerH: 50,
    drainWindowEnabled: false, drainFrom: 6, drainTo: 22, drainWindowPerH: null, levelStart: 500, levelMin: 100,
    levelMax: 1000, usualMode: "fixed_hours", usualFrom: 8, usualTo: 16, thermoOn: null, thermoOff: null, minRunH: 1,
    minOffH: 1, maxStarts: null, availEnabled: false, availFrom: 0, availTo: 24, startCost: 0,
  },
};

/** A fresh asset of the given type with a unique id. */
export function newAsset(kind: BufferKind, name: string, existing: AssetForm[]): AssetForm {
  let n = 1;
  while (existing.some((a) => a.id === `${kind}_${n}`)) n++;
  return { ...ASSET_PRESETS[kind], id: `${kind}_${n}`, name };
}

export function emptyConsumerForm(): ConsumerForm {
  return {
    name: "",
    state: "BY",
    city: "Nürnberg",
    baseNightKw: null,
    baseDayKw: null,
    dayFrom: 6,
    dayTo: 22,
    spotSharePct: null,
    fixedPrice: null,
    gridFee: null,
    levies: null,
    capacityCharge: null,
    currentPeakKw: null,
    hlEnabled: false,
    hlMonths: [1, 2, 11, 12],
    hlFrom: 8,
    hlTo: 12,
    hlMaxKw: null,
    assets: [],
    batteryEnabled: false,
    batteryKwh: null,
    batteryKw: null,
    batteryStartPct: null,
    batteryMinPct: null,
    batteryCycles: null,
    typicalUsed: [],
  };
}

/** Typical value of a top-level field; the current peak defaults to base load plus all plants. */
export function consumerTypical(form: ConsumerForm, field: ConsumerNumField): number | null {
  if (field === "currentPeakKw") {
    const base = form.baseDayKw ?? form.baseNightKw;
    if (base === null) return null;
    return base + form.assets.reduce((s, a) => s + (a.powerKw ?? 0), 0);
  }
  if (field === "baseDayKw") return form.baseNightKw;
  return CONSUMER_TYPICAL[field] ?? null;
}

export function assetTypical(asset: AssetForm, field: AssetNumField): number | null {
  const v = ASSET_PRESETS[asset.kind][field];
  return typeof v === "number" ? v : null;
}

/** Daily withdrawal from the buffer in buffer units. */
export function dailyDrain(a: AssetForm): number {
  const base = a.drainPerH ?? 0;
  if (!a.drainWindowEnabled || a.drainWindowPerH === null) return base * 24;
  const wh = windowHours(a.drainFrom, a.drainTo);
  return base * (24 - wh) + a.drainWindowPerH * wh;
}

export function validateConsumer(form: ConsumerForm): Issue[] {
  const c = new Checker();
  if (!form.name.trim()) c.error("name", "required");
  c.positive("baseNightKw", form.baseNightKw, true);
  c.optionalNonNegative("baseDayKw", form.baseDayKw);
  const spot = form.spotSharePct;
  if (spot !== null) c.within("spotSharePct", spot, 0, 100, "%");
  if (spot !== null && spot < 100) c.positive("fixedPrice", form.fixedPrice, true);
  c.optionalNonNegative("gridFee", form.gridFee);
  c.optionalNonNegative("levies", form.levies);
  c.optionalNonNegative("capacityCharge", form.capacityCharge);
  const peakOk = c.positive("currentPeakKw", form.currentPeakKw);
  if (form.hlEnabled) {
    c.positive("hlMaxKw", form.hlMaxKw);
    if (!form.hlMonths.length) c.error("hlMonths", "required");
  }
  if (!form.assets.length) c.error("assets", "noAssets");
  form.assets.forEach((a, i) => validateAsset(c, a, `assets.${i}`));
  if (form.batteryEnabled) {
    c.positive("batteryKwh", form.batteryKwh);
    c.positive("batteryKw", form.batteryKw);
    if (form.batteryStartPct !== null) c.within("batteryStartPct", form.batteryStartPct, 0, 100, "%");
    if (form.batteryMinPct !== null) c.within("batteryMinPct", form.batteryMinPct, 0, 100, "%");
    if (form.batteryCycles !== null) c.positive("batteryCycles", form.batteryCycles);
  }
  const base = form.baseDayKw ?? form.baseNightKw;
  if (peakOk && base !== null && form.currentPeakKw !== null) {
    const all = base + form.assets.reduce((s, a) => s + (a.powerKw ?? 0), 0);
    if (all > form.currentPeakKw * 1.001) c.note("currentPeakKw", "peakTight", { n: all, unit: "kW" }, { n: form.currentPeakKw, unit: "kW" });
  }
  return c.issues;
}

function validateAsset(c: Checker, a: AssetForm, p: string): void {
  if (!a.name.trim()) c.error(`${p}.name`, "required");
  const powerOk = c.positive(`${p}.powerKw`, a.powerKw);
  if (a.modulating && c.positive(`${p}.minKw`, a.minKw, true) && powerOk && (a.minKw ?? 0) > (a.powerKw ?? 0)) {
    c.error(`${p}.minKw`, "minAboveMax");
  }
  if (!a.unit.trim()) c.error(`${p}.unit`, "required");
  const kwhOk = c.positive(`${p}.kwhPerUnit`, a.kwhPerUnit);
  const drainOk = c.positive(`${p}.drainPerH`, a.drainPerH, true);
  if (a.drainWindowEnabled) c.positive(`${p}.drainWindowPerH`, a.drainWindowPerH, true);
  const minOk = c.positive(`${p}.levelMin`, a.levelMin, true);
  const maxOk = c.positive(`${p}.levelMax`, a.levelMax);
  const startOk = c.positive(`${p}.levelStart`, a.levelStart, true);
  const levelsOk = minOk && maxOk && (a.levelMin ?? 0) < (a.levelMax ?? 0);
  if (minOk && maxOk && !levelsOk) c.error(`${p}.levelMax`, "minMax");
  if (levelsOk && startOk && ((a.levelStart ?? 0) < (a.levelMin ?? 0) || (a.levelStart ?? 0) > (a.levelMax ?? 0))) {
    c.error(`${p}.levelStart`, "startOutside");
  }
  if (a.usualMode === "thermostat") {
    const onOk = c.positive(`${p}.thermoOn`, a.thermoOn, true);
    const offOk = c.positive(`${p}.thermoOff`, a.thermoOff, true);
    if (onOk && offOk && levelsOk) {
      const on = a.thermoOn ?? 0;
      const off = a.thermoOff ?? 0;
      if (!(on < off && on >= (a.levelMin ?? 0) && off <= (a.levelMax ?? 0))) c.error(`${p}.thermoOff`, "thermostatOrder");
    }
  }
  c.positive(`${p}.minRunH`, a.minRunH);
  c.positive(`${p}.minOffH`, a.minOffH);
  c.optionalNonNegative(`${p}.maxStarts`, a.maxStarts);
  c.optionalNonNegative(`${p}.startCost`, a.startCost);

  if (!(powerOk && kwhOk && drainOk && levelsOk)) return;
  const power = a.powerKw ?? 0;
  const kwh = a.kwhPerUnit ?? 1;
  const drainDay = dailyDrain(a);
  const unit = a.unit;
  const availH = a.availEnabled ? windowHours(a.availFrom, a.availTo) : 24;
  const maxDrainRate = Math.max(a.drainPerH ?? 0, a.drainWindowEnabled ? (a.drainWindowPerH ?? 0) : 0);
  if ((power * availH) / kwh < drainDay * 0.999) {
    c.note(`${p}.powerKw`, "tooSlow", a.name, { n: power / kwh, unit, digits: 1 }, { n: maxDrainRate, unit });
  } else if (a.usualMode === "fixed_hours" && drainDay > 0) {
    const fill = (power * windowHours(a.usualFrom, a.usualTo)) / kwh;
    if (fill < drainDay * 0.99) c.note(`${p}.usualTo`, "fillShort", a.name, { n: fill, unit }, { n: drainDay, unit });
    else if (fill > drainDay * 1.25) c.note(`${p}.usualTo`, "fillLong", a.name, { n: fill, unit }, { n: drainDay, unit });
  }
  const avgDrain = drainDay / 24;
  const usable = (a.levelMax ?? 0) - (a.levelMin ?? 0);
  if (avgDrain > 0 && usable / avgDrain < 2) c.note(`${p}.levelMax`, "smallBuffer", a.name, { n: usable / avgDrain, unit: "h", digits: 1 });
}

const win = (from: number, to: number): Hours => [from, to];

function assetToModel(a: AssetForm): BufferedLoad {
  const drain = a.drainPerH ?? 0;
  const profile: DailyValue[] | null =
    a.drainWindowEnabled && a.drainWindowPerH !== null ? [[a.drainFrom, a.drainTo, a.drainWindowPerH]] : null;
  return {
    id: a.id,
    name: a.name.trim(),
    name_de: a.nameDe?.trim() || null,
    kind: a.kind,
    p_max_kw: a.powerKw ?? 0,
    p_min_kw: a.modulating ? (a.minKw ?? 0) : 0,
    modulating: a.modulating,
    buffer_unit: a.unit.trim(),
    fill_per_kwh: round(1 / (a.kwhPerUnit ?? 1), 6),
    drain_per_h: drain,
    drain_daily_profile: profile,
    level_start: a.levelStart ?? 0,
    level_min: a.levelMin ?? 0,
    level_max: a.levelMax ?? 0,
    min_on_steps: hoursToSteps(a.minRunH, 0.25),
    min_off_steps: hoursToSteps(a.minOffH, 0.25),
    max_starts_per_day: a.maxStarts && a.maxStarts > 0 ? Math.round(a.maxStarts) : null,
    available_windows: a.availEnabled ? [win(a.availFrom, a.availTo)] : null,
    start_cost_eur: a.startCost ?? 0,
    baseline_mode: a.usualMode,
    baseline_hours: a.usualMode === "fixed_hours" ? [win(a.usualFrom, a.usualTo)] : [],
    thermostat_on_below: a.usualMode === "thermostat" ? a.thermoOn : null,
    thermostat_off_above: a.usualMode === "thermostat" ? a.thermoOff : null,
  };
}

/** Engine site from a valid form (call validateConsumer first). Empty optional fields take the typical value. */
export function consumerToSite(form: ConsumerForm): ConsumerSite {
  const typ = (field: ConsumerNumField): number => form[field] ?? CONSUMER_TYPICAL[field] ?? 0;
  const spotPct = typ("spotSharePct");
  const months: Record<string, Hours[]> = {};
  for (const m of form.hlMonths) months[String(m)] = [win(form.hlFrom, form.hlTo)];
  const base = form.baseNightKw ?? 0;
  const cap = form.batteryKwh ?? 0;
  return {
    role: "consumer",
    name: form.name.trim(),
    state: form.state || null,
    tariff: {
      spot_share: spotPct / 100,
      fixed_price_eur_mwh: spotPct < 100 ? typ("fixedPrice") : 0,
      grid_energy_charge_eur_mwh: typ("gridFee"),
      levies_eur_mwh: typ("levies"),
      capacity_charge_eur_kw_year: typ("capacityCharge"),
      current_annual_peak_kw: form.currentPeakKw ?? 0,
      high_load_windows: form.hlEnabled ? { windows_by_month: months, max_import_kw: form.hlMaxKw ?? 0 } : null,
    },
    base_load_kw: base,
    base_load_daily_profile:
      form.baseDayKw !== null && form.baseDayKw !== base ? [[form.dayFrom, form.dayTo, form.baseDayKw]] : null,
    assets: form.assets.map(assetToModel),
    battery: form.batteryEnabled
      ? {
          capacity_kwh: cap,
          p_charge_max_kw: form.batteryKw ?? 0,
          p_discharge_max_kw: form.batteryKw ?? 0,
          eta_charge: 0.95,
          eta_discharge: 0.95,
          soc_start_kwh: round((cap * (form.batteryStartPct ?? 50)) / 100),
          soc_min_kwh: round((cap * (form.batteryMinPct ?? 10)) / 100),
          soc_max_kwh: null,
          max_cycles_per_day: form.batteryCycles,
        }
      : null,
    pv_kw: null,
  };
}

const mean = (v: number | number[]): number => (Array.isArray(v) ? v.reduce((s, x) => s + x, 0) / Math.max(1, v.length) : v);

function assetFromModel(a: BufferedLoad): AssetForm {
  const profile = a.drain_daily_profile?.[0];
  const avail = a.available_windows?.[0];
  const usual = a.baseline_hours[0];
  return {
    id: a.id,
    kind: a.kind,
    name: a.name,
    nameDe: a.name_de ?? null,
    powerKw: a.p_max_kw,
    modulating: a.modulating,
    minKw: a.modulating ? a.p_min_kw : null,
    unit: a.buffer_unit,
    kwhPerUnit: round(1 / a.fill_per_kwh, 3),
    drainPerH: round(mean(a.drain_per_h), 3),
    drainWindowEnabled: !!profile,
    drainFrom: profile?.[0] ?? 6,
    drainTo: profile?.[1] ?? 22,
    drainWindowPerH: profile?.[2] ?? null,
    levelStart: a.level_start,
    levelMin: a.level_min,
    levelMax: a.level_max,
    usualMode: a.baseline_mode,
    usualFrom: usual?.[0] ?? 6,
    usualTo: usual?.[1] ?? 22,
    thermoOn: a.thermostat_on_below,
    thermoOff: a.thermostat_off_above,
    minRunH: stepsToHours(a.min_on_steps),
    minOffH: stepsToHours(a.min_off_steps),
    maxStarts: a.max_starts_per_day,
    availEnabled: !!avail,
    availFrom: avail?.[0] ?? 0,
    availTo: avail?.[1] ?? 24,
    startCost: a.start_cost_eur,
  };
}

/** Form from an engine site (presets, imported files, saved setups). */
export function consumerFromSite(site: ConsumerSite, city: City = "Nürnberg"): ConsumerForm {
  const t = site.tariff;
  const day = site.base_load_daily_profile?.[0];
  const hl = t.high_load_windows;
  const hlMonths = hl ? Object.keys(hl.windows_by_month).map(Number) : [1, 2, 11, 12];
  const firstWindow = hl ? Object.values(hl.windows_by_month)[0]?.[0] : undefined;
  const b = site.battery;
  return {
    name: site.name,
    state: site.state ?? "",
    city,
    baseNightKw: round(mean(site.base_load_kw), 1),
    baseDayKw: day ? day[2] : null,
    dayFrom: day?.[0] ?? 6,
    dayTo: day?.[1] ?? 22,
    spotSharePct: round(t.spot_share * 100, 1),
    fixedPrice: t.fixed_price_eur_mwh,
    gridFee: t.grid_energy_charge_eur_mwh,
    levies: t.levies_eur_mwh,
    capacityCharge: t.capacity_charge_eur_kw_year,
    currentPeakKw: t.current_annual_peak_kw,
    hlEnabled: !!hl,
    hlMonths,
    hlFrom: firstWindow?.[0] ?? 8,
    hlTo: firstWindow?.[1] ?? 12,
    hlMaxKw: hl?.max_import_kw ?? null,
    assets: site.assets.map(assetFromModel),
    batteryEnabled: !!b,
    batteryKwh: b?.capacity_kwh ?? null,
    batteryKw: b ? Math.max(b.p_charge_max_kw, b.p_discharge_max_kw) : null,
    batteryStartPct: b ? round((b.soc_start_kwh / b.capacity_kwh) * 100, 1) : null,
    batteryMinPct: b ? round((b.soc_min_kwh / b.capacity_kwh) * 100, 1) : null,
    batteryCycles: b?.max_cycles_per_day ?? null,
    typicalUsed: [],
  };
}
