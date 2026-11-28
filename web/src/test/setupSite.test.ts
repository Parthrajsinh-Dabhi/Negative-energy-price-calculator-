/**
 * Setup forms -> engine site JSON. Field names must match core/models.py exactly (pydantic would reject or
 * silently drop anything else), and values must satisfy the model's constraints.
 */
import { describe, expect, it } from "vitest";
import type { CHPSite, ConsumerSite, ReferencesResponse, SamplesResponse } from "../api/types";
import samplesJson from "../fixtures/samples.json";
import referencesJson from "../fixtures/references.json";
import { hasErrors } from "../lib/setup/common";
import {
  ASSET_PRESETS,
  consumerFromSite,
  consumerToSite,
  emptyConsumerForm,
  newAsset,
  validateConsumer,
} from "../lib/setup/consumer";
import { chpFromSite, chpToSite, chpTypical, emptyChpForm, validateChp, type ChpNumField } from "../lib/setup/chp";
import { exportSetup, parseSetupFile, setupFromSample } from "../state/setup";

const samples = samplesJson as unknown as SamplesResponse;
const refs = referencesJson as unknown as ReferencesResponse;
const NOW = Date.parse("2026-11-27T12:00:00+01:00");

/** Field names of the pydantic models in core/models.py. */
const MODEL = {
  ConsumerSite: ["role", "name", "state", "tariff", "base_load_kw", "base_load_daily_profile", "assets", "battery", "pv_kw"],
  Tariff: [
    "spot_share",
    "fixed_price_eur_mwh",
    "grid_energy_charge_eur_mwh",
    "levies_eur_mwh",
    "capacity_charge_eur_kw_year",
    "current_annual_peak_kw",
    "high_load_windows",
  ],
  HighLoadWindows: ["windows_by_month", "max_import_kw"],
  BufferedLoad: [
    "id", "name", "name_de", "kind", "p_max_kw", "p_min_kw", "modulating", "buffer_unit", "fill_per_kwh", "drain_per_h",
    "drain_daily_profile", "level_start", "level_min", "level_max", "min_on_steps", "min_off_steps",
    "max_starts_per_day", "available_windows", "start_cost_eur", "baseline_mode", "baseline_hours",
    "thermostat_on_below", "thermostat_off_above",
  ],
  Battery: [
    "capacity_kwh", "p_charge_max_kw", "p_discharge_max_kw", "eta_charge", "eta_discharge", "soc_start_kwh",
    "soc_min_kwh", "soc_max_kwh", "max_cycles_per_day",
  ],
  CHPSite: [
    "role", "name", "state", "chp", "boiler", "eboiler", "storage", "heat_demand", "fuel", "subsidy", "marketing",
    "baseline_on_below_frac", "baseline_off_above_frac",
  ],
  CHPUnit: [
    "p_el_max_kw", "p_el_min_kw", "eta_el", "eta_th", "start_cost_eur", "min_on_steps", "min_off_steps",
    "max_starts_per_day", "initially_on", "unavailable",
  ],
  GasBoiler: ["q_max_kw_th", "eta"],
  ElectricBoiler: ["p_max_kw", "eta", "extra_charges_eur_mwh"],
  HeatStorage: ["capacity_kwh_th", "level_start_kwh", "min_kwh", "max_kwh", "loss_frac_per_h"],
  HeatDemand: ["base_kw_th", "peak_kw_th", "design_temp_c", "heating_limit_c", "profile"],
  Fuel: [
    "gas_price_eur_mwh", "gas_price_basis", "hs_hi_ratio", "co2_scheme", "co2_price_eur_t",
    "co2_included_in_gas_price", "emission_factor_t_per_mwh",
  ],
  KWKGSubsidy: ["enabled", "surcharge_ct_kwh", "applies_to", "annual_hours_cap", "hours_used_ytd"],
  PowerMarketing: [
    "mode", "marketing_fee_eur_mwh", "site_load_kw", "metering", "purchase_price_mode", "purchase_price_eur_mwh",
    "purchase_adder_eur_mwh",
  ],
};

const keys = (o: object) => Object.keys(o).sort();
const expectFields = (o: object | null, model: keyof typeof MODEL) => {
  expect(o).not.toBeNull();
  expect(keys(o as object)).toEqual([...MODEL[model]].sort());
};

function checkConsumer(site: ConsumerSite) {
  expectFields(site, "ConsumerSite");
  expectFields(site.tariff, "Tariff");
  if (site.tariff.high_load_windows) expectFields(site.tariff.high_load_windows, "HighLoadWindows");
  if (site.battery) {
    expectFields(site.battery, "Battery");
    expect(site.battery.capacity_kwh).toBeGreaterThan(0);
    expect(site.battery.p_charge_max_kw).toBeGreaterThan(0);
  }
  expect(site.role).toBe("consumer");
  expect(site.tariff.spot_share).toBeGreaterThanOrEqual(0);
  expect(site.tariff.spot_share).toBeLessThanOrEqual(1);
  expect(site.tariff.current_annual_peak_kw).toBeGreaterThanOrEqual(0);
  for (const a of site.assets) {
    expectFields(a, "BufferedLoad");
    expect(a.id).toMatch(/^[a-z0-9_]+$/);
    expect(a.p_max_kw).toBeGreaterThan(0);
    expect(a.fill_per_kwh).toBeGreaterThan(0);
    expect(a.level_min).toBeLessThanOrEqual(a.level_start);
    expect(a.level_start).toBeLessThanOrEqual(a.level_max);
    expect(Number.isInteger(a.min_on_steps) && a.min_on_steps >= 1).toBe(true);
    expect(Number.isInteger(a.min_off_steps) && a.min_off_steps >= 1).toBe(true);
    if (a.max_starts_per_day !== null) expect(a.max_starts_per_day).toBeGreaterThanOrEqual(1);
    if (a.modulating) expect(a.p_min_kw).toBeLessThanOrEqual(a.p_max_kw);
    if (a.baseline_mode === "thermostat") {
      expect(a.thermostat_on_below).not.toBeNull();
      expect(a.thermostat_off_above).not.toBeNull();
    }
  }
  // JSON round trip keeps everything (no undefined, NaN or functions)
  expect(JSON.parse(JSON.stringify(site))).toEqual(site);
}

function checkChp(site: CHPSite) {
  expectFields(site, "CHPSite");
  expectFields(site.chp, "CHPUnit");
  expectFields(site.boiler, "GasBoiler");
  if (site.eboiler) expectFields(site.eboiler, "ElectricBoiler");
  expectFields(site.storage, "HeatStorage");
  expectFields(site.heat_demand, "HeatDemand");
  expectFields(site.fuel, "Fuel");
  if (site.subsidy) expectFields(site.subsidy, "KWKGSubsidy");
  expectFields(site.marketing, "PowerMarketing");
  const u = site.chp;
  expect(u.p_el_max_kw).toBeGreaterThan(0);
  expect(u.p_el_min_kw).toBeGreaterThanOrEqual(0);
  expect(u.eta_el > 0 && u.eta_el < 1).toBe(true);
  expect(u.eta_th > 0 && u.eta_th < 1).toBe(true);
  expect(u.min_on_steps).toBeGreaterThanOrEqual(1);
  expect(u.min_off_steps).toBeGreaterThanOrEqual(1);
  expect(site.boiler.q_max_kw_th).toBeGreaterThan(0);
  expect(site.boiler.eta > 0 && site.boiler.eta <= 1.1).toBe(true);
  expect(site.storage.capacity_kwh_th).toBeGreaterThan(0);
  expect(site.fuel.hs_hi_ratio).toBeGreaterThanOrEqual(1);
  expect(["hs", "hi"]).toContain(site.fuel.gas_price_basis);
  expect(["nehs", "eu_ets"]).toContain(site.fuel.co2_scheme);
  expect(site.fuel.co2_price_eur_t).toBeGreaterThanOrEqual(0);
  expect(JSON.parse(JSON.stringify(site))).toEqual(site);
}

describe("energy-manager setup", () => {
  it("an empty form is not saveable and says what is missing", () => {
    const issues = validateConsumer(emptyConsumerForm());
    expect(hasErrors(issues)).toBe(true);
    const fields = issues.filter((i) => i.level === "error").map((i) => i.field);
    expect(fields).toEqual(expect.arrayContaining(["name", "baseNightKw", "currentPeakKw", "assets"]));
  });

  it("a form typed from scratch with typical values gives a valid ConsumerSite", () => {
    const form = { ...emptyConsumerForm(), name: "Werk Süd", state: "BY", baseNightKw: 800, currentPeakKw: 4000 };
    form.assets = [newAsset("mill", "Mühle 1", []), newAsset("ev_fleet", "Flotte", [])];
    form.assets.push(newAsset("mill", "Mühle 2", form.assets));
    expect(form.assets.map((a) => a.id)).toEqual(["mill_1", "ev_fleet_1", "mill_2"]);
    const issues = validateConsumer(form);
    expect(issues.filter((i) => i.level === "error")).toEqual([]);
    const site = consumerToSite(form);
    checkConsumer(site);
    // empty tariff fields take the typical values instead of 0
    expect(site.tariff.spot_share).toBe(1);
    expect(site.tariff.grid_energy_charge_eur_mwh).toBe(25);
    expect(site.tariff.capacity_charge_eur_kw_year).toBe(100);
    expect(site.assets[0]?.min_on_steps).toBe(8);
    expect(site.assets[1]?.available_windows).toEqual([[18, 6]]);
  });

  it("high-load windows, day-shift base load and a battery map to the engine fields", () => {
    const form = {
      ...emptyConsumerForm(),
      name: "Kühlhaus",
      baseNightKw: 300,
      baseDayKw: 450,
      currentPeakKw: 1200,
      hlEnabled: true,
      hlMonths: [1, 12],
      hlFrom: 8,
      hlTo: 12,
      hlMaxKw: 900,
      batteryEnabled: true,
      batteryKwh: 1000,
      batteryKw: 500,
      assets: [newAsset("cold_store", "Kälte", [])],
    };
    const site = consumerToSite(form);
    checkConsumer(site);
    expect(site.tariff.high_load_windows).toEqual({ windows_by_month: { "1": [[8, 12]], "12": [[8, 12]] }, max_import_kw: 900 });
    expect(site.base_load_daily_profile).toEqual([[6, 22, 450]]);
    expect(site.battery?.soc_start_kwh).toBe(500);
    expect(site.battery?.soc_min_kwh).toBe(100);
  });

  it("plausibility notes do not block saving", () => {
    const asset = { ...newAsset("mill", "Mühle", []), usualFrom: 6, usualTo: 8 };
    const form = { ...emptyConsumerForm(), name: "X", baseNightKw: 100, currentPeakKw: 500, assets: [asset] };
    const issues = validateConsumer(form);
    expect(issues.some((i) => i.level === "note" && i.code === "fillShort")).toBe(true);
    expect(issues.some((i) => i.level === "note" && i.code === "peakTight")).toBe(true);
    expect(hasErrors(issues)).toBe(false);
  });

  it("all presets are valid", () => {
    for (const kind of Object.keys(ASSET_PRESETS) as (keyof typeof ASSET_PRESETS)[]) {
      const form = { ...emptyConsumerForm(), name: "P", baseNightKw: 100, currentPeakKw: 99_999, assets: [newAsset(kind, kind, [])] };
      expect(validateConsumer(form).filter((i) => i.level === "error")).toEqual([]);
      checkConsumer(consumerToSite(form));
    }
  });

  it.each(["cement_mill", "cold_store", "ev_depot"])("sample %s: site -> form -> site keeps the engine model", (id) => {
    const site = samples[id]?.site as ConsumerSite;
    const form = consumerFromSite(site);
    expect(validateConsumer(form).filter((i) => i.level === "error")).toEqual([]);
    const back = consumerToSite(form);
    checkConsumer(back);
    expect(back.tariff).toEqual(site.tariff);
    expect(back.assets.map((a) => a.id)).toEqual(site.assets.map((a) => a.id));
    expect(back.assets.map((a) => a.name_de)).toEqual(site.assets.map((a) => a.name_de ?? null));
    for (const [i, a] of back.assets.entries()) {
      const s = site.assets[i]!;
      expect(a.p_max_kw).toBe(s.p_max_kw);
      expect(a.level_min).toBe(s.level_min);
      expect(a.level_max).toBe(s.level_max);
      expect(a.baseline_mode).toBe(s.baseline_mode);
      expect(a.min_on_steps).toBe(s.min_on_steps);
      expect(a.fill_per_kwh).toBeCloseTo(s.fill_per_kwh, 3);
    }
  });
});

describe("CHP setup", () => {
  it("an empty form is not saveable", () => {
    const issues = validateChp(emptyChpForm(), refs, NOW);
    const fields = issues.filter((i) => i.level === "error").map((i) => i.field);
    expect(fields).toEqual(expect.arrayContaining(["name", "pElKw", "storeM3", "deltaT", "heatBaseKw", "heatPeakKw", "boilerKw", "gasPrice"]));
  });

  it("'I don't know' has a typical value for every optional field once the size is known", () => {
    const form = { ...emptyChpForm(), pElKw: 1000, heatBaseKw: 300, heatPeakKw: 2500 };
    const fields: ChpNumField[] = [
      "minLoadPct", "etaElPct", "etaThPct", "startCost", "minRunH", "minOffH", "maxStarts", "storeM3", "deltaT",
      "storeStartPct", "storeMinPct", "boilerKw", "boilerEtaPct", "gasPrice", "co2Price", "surchargeCt", "hoursUsed",
      "marketerFee", "eboilerKw", "eboilerEtaPct", "eboilerExtra",
    ];
    for (const f of fields) expect(chpTypical(form, f, refs, NOW), f).not.toBeNull();
    // KWKG hours used so far: pro rata of the 2026 cap of 3300 h by 27 Nov
    expect(chpTypical(form, "hoursUsed", refs, NOW)).toBeGreaterThan(2900);
    expect(chpTypical(form, "hoursUsed", refs, NOW)).toBeLessThan(3300);
    // gas is asked as the bill price: above the wholesale reference
    expect(chpTypical(form, "gasPrice", refs, NOW)).toBeGreaterThan(Number(refs.commodities.ttf?.value));
    expect(chpTypical({ ...form, co2Scheme: "eu_ets" }, "co2Price", refs, NOW)).toBe(90);
    expect(chpTypical(form, "co2Price", refs, NOW)).toBe(65);
  });

  it("a minimal form (size, store, heat, boiler, gas) gives a valid CHPSite with typical values", () => {
    const form = {
      ...emptyChpForm(),
      name: "Nahwärme Ost",
      pElKw: 1000,
      storeM3: 60,
      deltaT: 40,
      heatBaseKw: 300,
      heatPeakKw: 2500,
      boilerKw: 2500,
      gasPrice: 55,
    };
    expect(validateChp(form, refs, NOW).filter((i) => i.level === "error")).toEqual([]);
    const site = chpToSite(form, refs, NOW);
    checkChp(site);
    expect(site.storage.capacity_kwh_th).toBe(Math.round(60 * 1.163 * 40));
    expect(site.fuel.gas_price_basis).toBe("hs");
    expect(site.fuel.gas_price_eur_mwh).toBe(55);
    expect(site.subsidy?.surcharge_ct_kwh).toBeGreaterThan(0);
    expect(site.chp.p_el_min_kw).toBe(500);
  });

  it("a boiler of 0 kW is rejected (the engine needs a boiler > 0)", () => {
    const form = { ...emptyChpForm(), name: "X", pElKw: 500, storeM3: 30, deltaT: 40, heatBaseKw: 100, heatPeakKw: 800, boilerKw: 0, gasPrice: 50 };
    expect(validateChp(form, refs, NOW).some((i) => i.field === "boilerKw" && i.level === "error")).toBe(true);
  });

  it("notes when CHP + boiler cannot cover the coldest day, without blocking", () => {
    const form = { ...emptyChpForm(), name: "X", pElKw: 500, storeM3: 30, deltaT: 40, heatBaseKw: 100, heatPeakKw: 3000, boilerKw: 500, gasPrice: 50 };
    const issues = validateChp(form, refs, NOW);
    expect(issues.some((i) => i.code === "heatShort" && i.level === "note")).toBe(true);
    expect(hasErrors(issues)).toBe(false);
  });

  it("self consumption, e-boiler, CO2 included and EU ETS map to the engine fields", () => {
    const form = {
      ...emptyChpForm(),
      name: "Werk",
      pElKw: 2000,
      storeM3: 100,
      deltaT: 40,
      heatMode: "annual" as const,
      heatAnnualMwh: 12_000,
      boilerKw: 5000,
      gasPrice: 60,
      co2Scheme: "eu_ets" as const,
      co2Included: true,
      kwkgEnabled: false,
      marketingMode: "self_consumption" as const,
      siteLoadKw: 1500,
      eboilerEnabled: true,
      eboilerKw: 2000,
    };
    expect(validateChp(form, refs, NOW).filter((i) => i.level === "error")).toEqual([]);
    const site = chpToSite(form, refs, NOW);
    checkChp(site);
    expect(site.subsidy).toBeNull();
    expect(site.fuel.co2_included_in_gas_price).toBe(true);
    expect(site.fuel.co2_price_eur_t).toBe(0);
    expect(site.marketing).toEqual({
      mode: "self_consumption",
      marketing_fee_eur_mwh: 3,
      site_load_kw: 1500,
      metering: "net",
      purchase_price_mode: "fixed",
      purchase_price_eur_mwh: 220,
      purchase_adder_eur_mwh: null,
    });
    // spot-indexed purchase with full feed-in (separate metering)
    const spot = chpToSite({ ...form, metering: "full_feed_in" as const, purchaseMode: "spot_plus" as const }, refs, NOW);
    checkChp(spot);
    expect(spot.marketing).toMatchObject({
      metering: "full_feed_in",
      purchase_price_mode: "spot_plus",
      purchase_price_eur_mwh: null,
      purchase_adder_eur_mwh: 60,
    });
    expect(site.eboiler).toEqual({ p_max_kw: 2000, eta: 0.99, extra_charges_eur_mwh: 25 });
    expect(site.heat_demand.peak_kw_th).toBeGreaterThan(site.heat_demand.base_kw_th);
  });

  it.each(["chp_1mw", "chp_eboiler"])("sample %s: site -> form -> site keeps the engine model", (id) => {
    const site = samples[id]?.site as CHPSite;
    const form = chpFromSite(site);
    expect(validateChp(form, refs, NOW).filter((i) => i.level === "error")).toEqual([]);
    const back = chpToSite(form, refs, NOW);
    checkChp(back);
    expect(back.chp).toEqual({ ...site.chp, unavailable: [] });
    expect(back.fuel).toEqual(site.fuel);
    expect(back.boiler).toEqual(site.boiler);
    expect(back.eboiler).toEqual(site.eboiler);
    expect(back.storage.capacity_kwh_th).toBeCloseTo(site.storage.capacity_kwh_th, -1);
    expect(back.subsidy?.surcharge_ct_kwh).toBe(site.subsidy?.surcharge_ct_kwh);
    expect(back.marketing).toEqual(site.marketing);
  });
});

describe("export / import", () => {
  it("an exported file loads again for the same role only", () => {
    const entry = samples.chp_1mw!;
    const setup = setupFromSample("chp_1mw", entry, new Date(NOW));
    const text = exportSetup(setup);
    const back = parseSetupFile(text, "chp", new Date(NOW));
    expect(back?.site).toEqual(entry.site);
    expect(back?.role).toBe("chp");
    expect(parseSetupFile(text, "consumer")).toBeNull();
    expect(parseSetupFile("not json", "chp")).toBeNull();
  });

  it("a bare engine site JSON is accepted too", () => {
    const site = samples.cement_mill!.site;
    const back = parseSetupFile(JSON.stringify(site), "consumer");
    expect(back?.site).toEqual(site);
    expect(back?.city).toBe("Stuttgart");
  });
});
