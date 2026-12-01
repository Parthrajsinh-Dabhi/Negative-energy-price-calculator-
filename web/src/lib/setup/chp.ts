/**
 * CHP-operator setup: the wizard's form (units from data sheets and bills), typical values, validation
 * with plausibility notes, and conversion to/from the engine's CHPSite (core/models.py).
 */
import type { CHPSite, HeatProfile, ReferencesResponse } from "../../api/types";
import { Checker, hoursToSteps, round, stepsToHours, type City, type Issue } from "./common";

/** Water: 1.163 kWh per m³ and kelvin. */
export const KWH_PER_M3_K = 1.163;
export const DEFAULT_DEADLINE = "09:30";
/** Share of the year's mean demand that is base load / peak (linear degree-day model, German climate). */
const ANNUAL_BASE_FACTOR = 0.35;
const ANNUAL_PEAK_FACTOR = 2.95;

export interface ChpForm {
  name: string;
  state: string;
  city: City;
  pElKw: number | null;
  minLoadPct: number | null;
  etaElPct: number | null;
  etaThPct: number | null;
  startCost: number | null;
  minRunH: number | null;
  minOffH: number | null;
  maxStarts: number | null;
  initiallyOn: boolean;
  storeM3: number | null;
  deltaT: number | null;
  storeStartPct: number | null;
  storeMinPct: number | null;
  heatMode: "kw" | "annual";
  heatBaseKw: number | null;
  heatPeakKw: number | null;
  heatAnnualMwh: number | null;
  heatProfile: HeatProfile;
  boilerKw: number | null;
  boilerEtaPct: number | null;
  gasPrice: number | null;
  gasBasis: "hs" | "hi";
  co2Scheme: "nehs" | "eu_ets";
  co2Price: number | null;
  co2Included: boolean;
  kwkgEnabled: boolean;
  surchargeCt: number | null;
  hoursUsed: number | null;
  appliesTo: "feed_in" | "all";
  marketingMode: "feed_in" | "self_consumption";
  siteLoadKw: number | null;
  /** "net": one meter, CHP power covers the factory first; "full_feed_in": all power sold, factory load bought back */
  metering: "net" | "full_feed_in";
  /** "fixed" all-in purchase price, or "spot_plus" = day-ahead price + purchaseAdder */
  purchaseMode: "fixed" | "spot_plus";
  purchasePrice: number | null;
  purchaseAdder: number | null;
  marketerFee: number | null;
  /** "HH:MM" on the day before delivery */
  deadline: string;
  eboilerEnabled: boolean;
  eboilerKw: number | null;
  eboilerEtaPct: number | null;
  eboilerExtra: number | null;
  typicalUsed: string[];
}

export type ChpNumField = { [K in keyof ChpForm]: ChpForm[K] extends number | null ? K : never }[keyof ChpForm];

export function emptyChpForm(): ChpForm {
  return {
    name: "",
    state: "BY",
    city: "Nürnberg",
    pElKw: null,
    minLoadPct: null,
    etaElPct: null,
    etaThPct: null,
    startCost: null,
    minRunH: null,
    minOffH: null,
    maxStarts: null,
    initiallyOn: false,
    storeM3: null,
    deltaT: null,
    storeStartPct: null,
    storeMinPct: null,
    heatMode: "kw",
    heatBaseKw: null,
    heatPeakKw: null,
    heatAnnualMwh: null,
    heatProfile: "residential",
    boilerKw: null,
    boilerEtaPct: null,
    gasPrice: null,
    gasBasis: "hs",
    co2Scheme: "nehs",
    co2Price: null,
    co2Included: false,
    kwkgEnabled: true,
    surchargeCt: null,
    hoursUsed: null,
    appliesTo: "feed_in",
    marketingMode: "feed_in",
    siteLoadKw: null,
    metering: "net",
    purchaseMode: "fixed",
    purchasePrice: null,
    purchaseAdder: null,
    marketerFee: null,
    deadline: DEFAULT_DEADLINE,
    eboilerEnabled: false,
    eboilerKw: null,
    eboilerEtaPct: null,
    eboilerExtra: null,
    typicalUsed: [],
  };
}

/**
 * KWKG 2025 §7(1) surcharge bands for fed-in power (ct/kWh), applied to the plant's capacity slices.
 * Plants of at most 50 kW get 16 ct/kWh on all fed-in power instead (§7(3a)).
 */
const KWKG_SMALL_PLANT_KW = 50;
const KWKG_SMALL_PLANT_CT = 16;
const KWKG_BANDS: [number, number][] = [
  [50, 8],
  [100, 6],
  [250, 5],
  [2000, 4.4],
  [Number.POSITIVE_INFINITY, 3.4],
];

export function bandWeightedSurcharge(pKw: number): number {
  if (pKw > 0 && pKw <= KWKG_SMALL_PLANT_KW) return KWKG_SMALL_PLANT_CT;
  let prev = 0;
  let sum = 0;
  for (const [upTo, ct] of KWKG_BANDS) {
    const slice = Math.max(0, Math.min(pKw, upTo) - prev);
    sum += slice * ct;
    prev = upTo;
    if (pKw <= upTo) break;
  }
  return pKw > 0 ? round(sum / pKw, 2) : 0;
}

/** Heat output of the CHP at full load (kW_th). */
export function chpHeatKw(form: ChpForm): number | null {
  if (form.pElKw === null || !form.etaElPct || form.etaThPct === null) return null;
  return (form.pElKw * form.etaThPct) / form.etaElPct;
}

export function storeCapacityKwh(form: ChpForm): number | null {
  if (form.storeM3 === null || form.deltaT === null) return null;
  return round(form.storeM3 * KWH_PER_M3_K * form.deltaT, 0);
}

/** (base, peak) heat demand in kW_th from the form, either typed or derived from the annual MWh. */
export function heatBasePeak(form: ChpForm): [number, number] | null {
  if (form.heatMode === "annual") {
    if (form.heatAnnualMwh === null) return null;
    const avg = (form.heatAnnualMwh * 1000) / 8760;
    return [round(avg * ANNUAL_BASE_FACTOR, 0), round(avg * ANNUAL_PEAK_FACTOR, 0)];
  }
  if (form.heatBaseKw === null || form.heatPeakKw === null) return null;
  return [form.heatBaseKw, form.heatPeakKw];
}

/** Fraction of the calendar year that has passed at `nowMs` (Berlin dates are close enough here). */
function yearFraction(nowMs: number): number {
  const d = new Date(nowMs);
  const start = Date.UTC(d.getUTCFullYear(), 0, 1);
  const end = Date.UTC(d.getUTCFullYear() + 1, 0, 1);
  return (nowMs - start) / (end - start);
}

/**
 * Typical value of a field, given the rest of the form, the dated references (gas, CO2, KWKG cap) and the
 * current time (subsidised hours used so far are assumed pro rata).
 */
export function chpTypical(form: ChpForm, field: ChpNumField, refs: ReferencesResponse | null, nowMs: number): number | null {
  const heat = chpHeatKw(form);
  switch (field) {
    case "minLoadPct":
      return 50;
    case "etaElPct":
      return 40;
    case "etaThPct":
      return 48;
    case "startCost":
      return form.pElKw !== null ? round(form.pElKw * 0.015, 0) : 15;
    case "minRunH":
      return 2;
    case "minOffH":
      return 1;
    case "maxStarts":
      return 4;
    case "storeM3":
      return form.pElKw !== null ? round(form.pElKw * 0.05, 0) : null;
    case "deltaT":
      return 40;
    case "storeStartPct":
      return 50;
    case "storeMinPct":
      return 0;
    case "heatBaseKw":
      return heat !== null ? round(heat * 0.25, 0) : null;
    case "heatPeakKw":
      return heat !== null ? round(heat * 2, 0) : null;
    case "boilerKw": {
      const bp = heatBasePeak(form);
      return bp ? bp[1] : null;
    }
    case "boilerEtaPct":
      return 92;
    case "gasPrice":
      // bill price: wholesale (TTF) plus about 15 EUR/MWh grid fee and taxes after refunds
      return refs?.commodities.ttf ? round(Number(refs.commodities.ttf.value) + 15, 0) : 60;
    case "co2Price": {
      const key = form.co2Scheme === "eu_ets" ? "eua" : "nehs";
      const ref = refs?.commodities[key];
      return ref ? Number(ref.value) : form.co2Scheme === "eu_ets" ? 90 : 65;
    }
    case "surchargeCt":
      return form.pElKw !== null ? bandWeightedSurcharge(form.pElKw) : null;
    case "hoursUsed": {
      const year = new Date(nowMs).getUTCFullYear();
      const cap = refs?.kwkg_hours_cap[String(year)] ?? 3300;
      return round(cap * yearFraction(nowMs), 0);
    }
    case "purchasePrice":
      return 220;
    case "purchaseAdder":
      // grid fee ~30 + levies/taxes ~25 + supplier margin ~5 EUR/MWh on top of the day-ahead price
      return 60;
    case "marketerFee":
      return 3;
    case "eboilerKw":
      return form.pElKw;
    case "eboilerEtaPct":
      return 99;
    case "eboilerExtra":
      return 25;
    default:
      return null;
  }
}

export function validateChp(form: ChpForm, refs: ReferencesResponse | null, nowMs: number): Issue[] {
  const c = new Checker();
  if (!form.name.trim()) c.error("name", "required");
  const pOk = c.positive("pElKw", form.pElKw);
  if (form.minLoadPct !== null) c.within("minLoadPct", form.minLoadPct, 0, 100, "%");
  const elOk = form.etaElPct === null || c.within("etaElPct", form.etaElPct, 15, 55, "%");
  const thOk = form.etaThPct === null || c.within("etaThPct", form.etaThPct, 20, 70, "%");
  const etaSum = (form.etaElPct ?? 40) + (form.etaThPct ?? 48);
  if (elOk && thOk) {
    if (etaSum >= 100) c.error("etaThPct", "etaSum");
    else if (etaSum > 95) c.note("etaThPct", "etaHigh");
  }
  c.optionalNonNegative("startCost", form.startCost);
  if (form.minRunH !== null) c.positive("minRunH", form.minRunH);
  if (form.minOffH !== null) c.positive("minOffH", form.minOffH);
  c.optionalNonNegative("maxStarts", form.maxStarts);

  const volumeOk = c.positive("storeM3", form.storeM3);
  const spreadOk = c.within("deltaT", form.deltaT, 5, 80, "K");
  const storeOk = volumeOk && spreadOk;
  if (form.storeStartPct !== null) c.within("storeStartPct", form.storeStartPct, 0, 100, "%");
  if (form.storeMinPct !== null) c.within("storeMinPct", form.storeMinPct, 0, 90, "%");
  if (form.storeStartPct !== null && form.storeMinPct !== null && form.storeStartPct < form.storeMinPct) {
    c.error("storeStartPct", "startOutside");
  }
  if (form.heatMode === "annual") c.positive("heatAnnualMwh", form.heatAnnualMwh);
  else {
    const bOk = c.positive("heatBaseKw", form.heatBaseKw, true);
    const pkOk = c.positive("heatPeakKw", form.heatPeakKw);
    if (bOk && pkOk && (form.heatBaseKw ?? 0) > (form.heatPeakKw ?? 0)) c.error("heatBaseKw", "baseAbovePeak");
  }
  const boilerOk = c.positive("boilerKw", form.boilerKw);
  if (form.boilerEtaPct !== null) c.within("boilerEtaPct", form.boilerEtaPct, 60, 110, "%");

  const gasOk = c.positive("gasPrice", form.gasPrice, true);
  if (gasOk && form.gasPrice !== null && (form.gasPrice < 15 || form.gasPrice > 200)) {
    c.note("gasPrice", "gasOdd", { n: form.gasPrice, unit: "€/MWh", digits: 2 });
  }
  if (!form.co2Included) c.optionalNonNegative("co2Price", form.co2Price);
  if (form.kwkgEnabled) {
    c.optionalNonNegative("surchargeCt", form.surchargeCt);
    c.optionalNonNegative("hoursUsed", form.hoursUsed);
    const year = new Date(nowMs).getUTCFullYear();
    const cap = refs?.kwkg_hours_cap[String(year)] ?? 3300;
    if (form.hoursUsed !== null && form.hoursUsed > cap) {
      c.note("hoursUsed", "hoursOverCap", { n: form.hoursUsed, unit: "h" }, { n: cap, unit: "h" });
    }
  }
  if (form.marketingMode === "self_consumption" && (form.siteLoadKw === null || form.siteLoadKw <= 0)) {
    c.error("siteLoadKw", "selfNeedsLoad");
  }
  if (form.marketingMode === "self_consumption") {
    if (form.purchaseMode === "fixed") c.optionalNonNegative("purchasePrice", form.purchasePrice);
    else c.optionalNonNegative("purchaseAdder", form.purchaseAdder);
  }
  c.optionalNonNegative("marketerFee", form.marketerFee);
  if (form.eboilerEnabled) {
    c.positive("eboilerKw", form.eboilerKw);
    if (form.eboilerEtaPct !== null) c.within("eboilerEtaPct", form.eboilerEtaPct, 80, 100, "%");
    c.optionalNonNegative("eboilerExtra", form.eboilerExtra);
  }

  // plausibility
  const heat = chpHeatKw({ ...form, etaElPct: form.etaElPct ?? 40, etaThPct: form.etaThPct ?? 48 });
  const bp = heatBasePeak(form);
  if (pOk && boilerOk && heat !== null && bp) {
    const boiler = form.boilerKw ?? 0;
    const eb = form.eboilerEnabled ? (form.eboilerKw ?? 0) * ((form.eboilerEtaPct ?? 99) / 100) : 0;
    const have = heat + boiler + eb;
    if (have < bp[1] * 0.999) c.note("boilerKw", "heatShort", { n: have, unit: "kW" }, { n: bp[1], unit: "kW" });
  }
  const cap = storeCapacityKwh(form);
  if (storeOk && heat !== null && cap !== null && heat > 0) {
    const hours = (cap * (1 - (form.storeMinPct ?? 0) / 100)) / heat;
    if (hours < 1) c.note("storeM3", "smallStore", { n: hours, unit: "h", digits: 1 });
  }
  return c.issues;
}

/** Engine site from a valid form (call validateChp first). Empty optional fields fall back to typical values. */
export function chpToSite(form: ChpForm, refs: ReferencesResponse | null, nowMs: number): CHPSite {
  const v = (field: ChpNumField): number => form[field] ?? chpTypical(form, field, refs, nowMs) ?? 0;
  const p = form.pElKw ?? 0;
  const capacity = storeCapacityKwh(form) ?? 0;
  const [base, peak] = heatBasePeak(form) ?? [0, 0];
  const maxStarts = form.maxStarts ?? chpTypical(form, "maxStarts", refs, nowMs);
  const self = form.marketingMode === "self_consumption";
  return {
    role: "chp",
    name: form.name.trim(),
    state: form.state || null,
    chp: {
      p_el_max_kw: p,
      p_el_min_kw: round((p * v("minLoadPct")) / 100, 1),
      eta_el: v("etaElPct") / 100,
      eta_th: v("etaThPct") / 100,
      start_cost_eur: v("startCost"),
      min_on_steps: hoursToSteps(form.minRunH, 2),
      min_off_steps: hoursToSteps(form.minOffH, 1),
      max_starts_per_day: maxStarts && maxStarts > 0 ? Math.round(maxStarts) : null,
      initially_on: form.initiallyOn,
      unavailable: [],
    },
    boiler: { q_max_kw_th: v("boilerKw"), eta: v("boilerEtaPct") / 100 },
    eboiler: form.eboilerEnabled
      ? { p_max_kw: v("eboilerKw"), eta: v("eboilerEtaPct") / 100, extra_charges_eur_mwh: v("eboilerExtra") }
      : null,
    storage: {
      capacity_kwh_th: capacity,
      level_start_kwh: round((capacity * v("storeStartPct")) / 100, 0),
      min_kwh: round((capacity * v("storeMinPct")) / 100, 0),
      max_kwh: null,
      loss_frac_per_h: 0.005,
    },
    heat_demand: { base_kw_th: base, peak_kw_th: peak, design_temp_c: -12, heating_limit_c: 15, profile: form.heatProfile },
    fuel: {
      gas_price_eur_mwh: v("gasPrice"),
      gas_price_basis: form.gasBasis,
      hs_hi_ratio: 1.11,
      co2_scheme: form.co2Scheme,
      co2_price_eur_t: form.co2Included ? 0 : v("co2Price"),
      co2_included_in_gas_price: form.co2Included,
      emission_factor_t_per_mwh: 0.201,
    },
    subsidy: form.kwkgEnabled
      ? {
          enabled: true,
          surcharge_ct_kwh: v("surchargeCt"),
          applies_to: form.appliesTo,
          annual_hours_cap: null,
          hours_used_ytd: v("hoursUsed"),
        }
      : null,
    marketing: {
      mode: form.marketingMode,
      marketing_fee_eur_mwh: v("marketerFee"),
      site_load_kw: self ? form.siteLoadKw : null,
      metering: self ? form.metering : "net",
      purchase_price_mode: self ? form.purchaseMode : "fixed",
      purchase_price_eur_mwh: self && form.purchaseMode === "fixed" ? v("purchasePrice") : null,
      purchase_adder_eur_mwh: self && form.purchaseMode === "spot_plus" ? v("purchaseAdder") : null,
    },
    baseline_on_below_frac: 0.3,
    baseline_off_above_frac: 0.9,
  };
}

const mean = (v: number | number[] | null): number | null =>
  v === null ? null : Array.isArray(v) ? v.reduce((s, x) => s + x, 0) / Math.max(1, v.length) : v;

/** Form from an engine site (presets, imported files). The store volume assumes a 40 K spread. */
export function chpFromSite(site: CHPSite, city: City = "Nürnberg", deadline = DEFAULT_DEADLINE): ChpForm {
  const u = site.chp;
  const deltaT = 40;
  const cap = site.storage.capacity_kwh_th;
  const sub = site.subsidy;
  return {
    name: site.name,
    state: site.state ?? "",
    city,
    pElKw: u.p_el_max_kw,
    minLoadPct: round((u.p_el_min_kw / u.p_el_max_kw) * 100, 1),
    etaElPct: round(u.eta_el * 100, 1),
    etaThPct: round(u.eta_th * 100, 1),
    startCost: u.start_cost_eur,
    minRunH: stepsToHours(u.min_on_steps),
    minOffH: stepsToHours(u.min_off_steps),
    maxStarts: u.max_starts_per_day,
    initiallyOn: u.initially_on,
    storeM3: round(cap / (KWH_PER_M3_K * deltaT), 1),
    deltaT,
    storeStartPct: round((site.storage.level_start_kwh / cap) * 100, 1),
    storeMinPct: round((site.storage.min_kwh / cap) * 100, 1),
    heatMode: "kw",
    heatBaseKw: site.heat_demand.base_kw_th,
    heatPeakKw: site.heat_demand.peak_kw_th,
    heatAnnualMwh: null,
    heatProfile: site.heat_demand.profile,
    boilerKw: site.boiler.q_max_kw_th,
    boilerEtaPct: round(site.boiler.eta * 100, 1),
    gasPrice: site.fuel.gas_price_eur_mwh,
    gasBasis: site.fuel.gas_price_basis ?? "hs",
    co2Scheme: site.fuel.co2_scheme,
    co2Price: site.fuel.co2_price_eur_t,
    co2Included: site.fuel.co2_included_in_gas_price,
    kwkgEnabled: !!sub?.enabled,
    surchargeCt: sub?.surcharge_ct_kwh ?? null,
    hoursUsed: sub?.hours_used_ytd ?? null,
    appliesTo: sub?.applies_to ?? "feed_in",
    marketingMode: site.marketing.mode,
    siteLoadKw: round(mean(site.marketing.site_load_kw) ?? 0, 1) || null,
    metering: site.marketing.metering ?? "net",
    purchaseMode: site.marketing.purchase_price_mode ?? "fixed",
    purchasePrice: site.marketing.purchase_price_eur_mwh ?? null,
    purchaseAdder: site.marketing.purchase_adder_eur_mwh ?? null,
    marketerFee: site.marketing.marketing_fee_eur_mwh,
    deadline,
    eboilerEnabled: !!site.eboiler,
    eboilerKw: site.eboiler?.p_max_kw ?? null,
    eboilerEtaPct: site.eboiler ? round(site.eboiler.eta * 100, 1) : null,
    eboilerExtra: site.eboiler?.extra_charges_eur_mwh ?? null,
    typicalUsed: [],
  };
}
