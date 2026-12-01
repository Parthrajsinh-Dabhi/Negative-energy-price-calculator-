/**
 * Types of the JSON API (docs/APP_SPEC.md section D "API") and of the engine's site models
 * (core/models.py). Timestamps are ISO 8601 strings with offset (Europe/Berlin), e.g.
 * "2026-11-28T00:00:00+01:00". Time series are columnar: one array per column, index-aligned with `t`.
 * Missing numbers are `null` (JSON has no NaN).
 */

export type Role = "consumer" | "chp";
/** Daily local window (start_hour, end_hour), end exclusive, may wrap midnight. */
export type Hours = [number, number];
/** (start_hour, end_hour, value) repeating every day. */
export type DailyValue = [number, number, number];
export type Num = number | null;

// ---------------------------------------------------------------------------------------------
// Site models (core/models.py)
// ---------------------------------------------------------------------------------------------

export interface HighLoadWindows {
  /** month "1".."12" -> daily windows */
  windows_by_month: Record<string, Hours[]>;
  max_import_kw: number;
}

export interface Tariff {
  spot_share: number;
  fixed_price_eur_mwh: number;
  grid_energy_charge_eur_mwh: number;
  levies_eur_mwh: number;
  capacity_charge_eur_kw_year: number;
  current_annual_peak_kw: number;
  high_load_windows: HighLoadWindows | null;
}

export type BufferKind = "mill" | "cold_store" | "tank" | "ev_fleet" | "other";

export interface BufferedLoad {
  id: string;
  name: string;
  /** German display name (headlines, German UI); null = use `name` */
  name_de?: string | null;
  kind: BufferKind;
  p_max_kw: number;
  p_min_kw: number;
  modulating: boolean;
  buffer_unit: string;
  fill_per_kwh: number;
  drain_per_h: number | number[];
  drain_daily_profile: DailyValue[] | null;
  level_start: number;
  level_min: number;
  level_max: number;
  min_on_steps: number;
  min_off_steps: number;
  max_starts_per_day: number | null;
  available_windows: Hours[] | null;
  start_cost_eur: number;
  baseline_mode: "fixed_hours" | "thermostat";
  baseline_hours: Hours[];
  thermostat_on_below: number | null;
  thermostat_off_above: number | null;
}

export interface Battery {
  capacity_kwh: number;
  p_charge_max_kw: number;
  p_discharge_max_kw: number;
  eta_charge: number;
  eta_discharge: number;
  soc_start_kwh: number;
  soc_min_kwh: number;
  soc_max_kwh: number | null;
  max_cycles_per_day: number | null;
}

export interface ConsumerSite {
  role: "consumer";
  name: string;
  /** ISO 3166-2:DE subdivision without "DE-", e.g. "BY"; null = national holidays only */
  state: string | null;
  tariff: Tariff;
  base_load_kw: number | number[];
  base_load_daily_profile: DailyValue[] | null;
  assets: BufferedLoad[];
  battery: Battery | null;
  pv_kw: number | number[] | null;
}

export interface CHPUnit {
  p_el_max_kw: number;
  p_el_min_kw: number;
  eta_el: number;
  eta_th: number;
  start_cost_eur: number;
  min_on_steps: number;
  min_off_steps: number;
  max_starts_per_day: number | null;
  initially_on: boolean;
  /** maintenance periods [start, end) as ISO timestamps */
  unavailable: [string, string][];
}

export interface GasBoiler {
  q_max_kw_th: number;
  eta: number;
}

export interface ElectricBoiler {
  p_max_kw: number;
  eta: number;
  extra_charges_eur_mwh: number;
}

export interface HeatStorage {
  capacity_kwh_th: number;
  level_start_kwh: number;
  min_kwh: number;
  max_kwh: number | null;
  loss_frac_per_h: number;
}

export type HeatProfile = "flat" | "residential" | "office" | "process";

export interface HeatDemand {
  base_kw_th: number;
  peak_kw_th: number;
  design_temp_c: number;
  heating_limit_c: number;
  profile: HeatProfile;
}

export interface Fuel {
  gas_price_eur_mwh: number;
  gas_price_basis: "hs" | "hi";
  hs_hi_ratio: number;
  co2_scheme: "nehs" | "eu_ets";
  co2_price_eur_t: number;
  co2_included_in_gas_price: boolean;
  emission_factor_t_per_mwh: number;
}

export interface KWKGSubsidy {
  enabled: boolean;
  surcharge_ct_kwh: number;
  applies_to: "feed_in" | "all";
  annual_hours_cap: number | null;
  hours_used_ytd: number;
}

export interface PowerMarketing {
  mode: "feed_in" | "self_consumption";
  marketing_fee_eur_mwh: number;
  site_load_kw: number | number[] | null;
  /** self_consumption: "net" = CHP power serves the site load first (one meter); "full_feed_in" = all power
   * may be sold and the load bought back (separate metering) */
  metering: "net" | "full_feed_in";
  /** self_consumption: "fixed" all-in purchase price, or day-ahead spot + purchase_adder_eur_mwh */
  purchase_price_mode: "fixed" | "spot_plus";
  /** fixed mode: all-in price avoided per MWh used on site */
  purchase_price_eur_mwh: number | null;
  /** spot_plus mode: grid fees + levies/taxes + margin on top of the day-ahead price */
  purchase_adder_eur_mwh: number | null;
}

export interface CHPSite {
  role: "chp";
  name: string;
  state: string | null;
  chp: CHPUnit;
  boiler: GasBoiler;
  eboiler: ElectricBoiler | null;
  storage: HeatStorage;
  heat_demand: HeatDemand;
  fuel: Fuel;
  subsidy: KWKGSubsidy | null;
  marketing: PowerMarketing;
  baseline_on_below_frac: number;
  baseline_off_above_frac: number;
}

export type Site = ConsumerSite | CHPSite;

// ---------------------------------------------------------------------------------------------
// Common
// ---------------------------------------------------------------------------------------------

/** Error body of every non-2xx response. */
export interface ApiErrorBody {
  error: string;
  message_de: string;
  message_en: string;
  /** invalid input: which fields failed, e.g. [{loc: "tariff.spot_share", msg: "..."}] (technical view only) */
  details?: unknown;
}

export interface HealthResponse {
  status: "ok" | string;
  version?: string;
  time?: string;
  /** web/dist exists and is served at / */
  web_built?: boolean;
}

/** A dated value the user did not necessarily type (APP_SPEC A.3). */
export interface Assumption {
  key: string;
  value: number | string;
  unit: string;
  source: string;
  /** German wording of `source` */
  source_de?: string;
  as_of: string;
  user_set: boolean;
}

export interface ReferenceValue {
  value: number | string;
  unit: string;
  as_of: string;
  source: string;
  source_de?: string;
}

// ---------------------------------------------------------------------------------------------
// GET /api/samples, GET /api/references, GET /api/prices
// ---------------------------------------------------------------------------------------------

export interface SampleEntry {
  label_de: string;
  label_en: string;
  description_de: string;
  description_en: string;
  role: Role;
  site: Site;
}

export type SamplesResponse = Record<string, SampleEntry>;

export interface ReferencesResponse {
  rules_as_of: string;
  /** "ttf" (€/MWh Hs), "eua" (€/t), "nehs" (€/t) */
  commodities: Record<string, ReferenceValue>;
  /** calendar year -> maximum subsidised KWKG full-load hours */
  kwkg_hours_cap: Record<string, number>;
  defaults: Record<string, ReferenceValue>;
  sources: Record<string, string>;
  /** German wording of `sources` */
  sources_de: Record<string, string>;
}

export interface PricesResponse {
  t: string[];
  price: Num[];
  is_forecast: boolean[];
  source: string;
  license: string;
  fetched_at: string;
  from_cache: boolean;
  published_until: string;
}

// ---------------------------------------------------------------------------------------------
// POST /api/plan
// ---------------------------------------------------------------------------------------------

export interface PlanRequest {
  site: Site;
  day: "next" | "today" | string;
  use_forecast: boolean;
  /** forecast days added after the last published day (1..7, default 1) */
  forecast_days?: number;
  city?: string;
  lat?: number;
  lon?: number;
  /** assumption keys the user typed in themselves (Assumption.user_set) */
  user_set?: string[];
}

export interface PlanSource {
  /** same as `prices` / `prices_fetched_at` / `prices_license` */
  name: string;
  fetched_at: string | null;
  license: string;
  prices: string;
  prices_license: string;
  prices_fetched_at: string | null;
  /** end of the last published step (exclusive) */
  published_until: string;
  forecast: string | null;
  forecast_made_at: string | null;
  weather: string | null;
  weather_fetched_at: string | null;
  from_cache: boolean;
}

export interface PlanHorizon {
  start: string;
  end: string;
  steps: number;
  forecast_steps: number;
}

/** Engine reason labels (core/economics.py REASONS_CONSUMER / REASONS_CHP). */
export type ReasonKey =
  | "runs: cheap"
  | "runs: buffer needs it"
  | "off: expensive"
  | "off: not available"
  | "runs: pays"
  | "runs: needed for heat"
  | "off: does not pay"
  | "off: store full"
  | "off: unavailable";

export interface PlanBlock {
  asset_id: string;
  /** English name (site data); use asset_name_de in German */
  asset_name: string;
  asset_name_de: string;
  start: string;
  end: string;
  avg_price_eur_mwh: number;
  energy_kwh: number;
  reason: ReasonKey | string;
  /** one plain sentence why the block is there */
  reason_en: string;
  reason_de: string;
}

export type GuaranteeKey =
  | "no_new_peak"
  | "buffer_within"
  | "storage_within"
  | "heat_covered"
  | "high_load_avoided"
  | "same_output_as_usual";

export interface Guarantee {
  key: GuaranteeKey | string;
  ok: boolean;
  /** e.g. buffer_within: {asset_id, asset_name, kind, min, max, unit, lowest, highest} */
  params: Record<string, number | string | boolean | null>;
}

export interface PlanAnswer {
  /** baseline cost - plan cost over the horizon; > 0 means the plan is better */
  saving_eur: number;
  /** (worst, best) when forecast hours are re-priced at P10 / P90; null for published prices only */
  saving_range_eur: [number, number] | null;
  compare_to: "usual" | "heat_led";
  blocks: PlanBlock[];
  guarantees: Guarantee[];
  /** no plan was better than usual: the usual schedule is the plan (saving 0) */
  kept_usual: boolean;
  /** saving of the cash components alone (without the non-cash "kwk_hours_value") */
  cash_saving_eur: number;
  /** one plain sentence on the KWKG-hours value in the saving; "" if there is none */
  saving_note_en: string;
  saving_note_de: string;
}

/** Schedule columns (core/models.py SCHEDULE_COLUMNS_*), one array per column. */
export type ScheduleColumns = Record<string, Num[]>;

export interface PlanSeries {
  t: string[];
  price: Num[];
  is_forecast: boolean[];
  price_p10?: Num[];
  price_p90?: Num[];
  plan: ScheduleColumns;
  baseline: ScheduleColumns;
}

export interface CostSide {
  /** EUR per component; costs positive, revenues negative (core/economics.py). CHP plans with a KWKG
   * shadow price also carry the non-cash "kwk_hours_value" (baseline side 0). */
  components: Record<string, number>;
  total: number;
  kpis: Record<string, number>;
}

export interface CostDelta {
  /** baseline - plan per component; > 0 = the plan is better */
  components: Record<string, number>;
  total: number;
}

export interface PlanCosts {
  plan: CostSide;
  baseline: CostSide;
  delta: CostDelta;
}

/**
 * Per-step explanation of the plan (core/economics.explain_steps): `t`, `reason`, one `<component>_eur`
 * column per cost component, `total_eur`, and for CHP the margin columns `*_eur_mwh_el`.
 */
export interface PlanExplain {
  t: string[];
  reason: string[];
  [column: string]: Array<string | number | null>;
}

export interface SubsidyStatus {
  cap_hours: number;
  used_ytd: number;
  remaining: number;
  /** subsidised full-load hours the plan uses in this horizon */
  plan_hours: number;
  projected_year_end: number;
  shadow_price_eur_mwh: number;
  note: string;
}

export interface PlanResponse {
  site_name: string;
  role: Role;
  generated_at: string;
  source: PlanSource;
  horizon: PlanHorizon;
  answer: PlanAnswer;
  headline_en: string;
  headline_de: string;
  series: PlanSeries;
  costs: PlanCosts;
  explain: PlanExplain;
  chp?: { subsidy: SubsidyStatus } | null;
  assumptions: Assumption[];
  warnings: string[];
  /** German wording of `warnings` */
  warnings_de?: string[];
  violations: string[];
  solve_seconds: number;
  /** optimiser status, e.g. "optimal", "time_limit" */
  status: string;
  /** KWKG shadow price used for the plan (0 = hours not scarce / consumer) */
  shadow_price_eur_mwh: number;
}

// ---------------------------------------------------------------------------------------------
// POST /api/backtest, GET /api/backtest/{id}, POST /api/load-upload
// ---------------------------------------------------------------------------------------------

export interface BacktestRequest {
  site: Site;
  start: string;
  end: string;
}

export interface BacktestMonth {
  /** "YYYY-MM" */
  month: string;
  days: number;
  baseline_eur: number;
  plan_eur: number;
  saving_eur: number;
  days_worse: number;
}

export interface BacktestTotals {
  baseline_eur: number;
  plan_eur: number;
  saving_eur: number;
  energy_saving_eur: number;
  /** consumer: capacity charge counted once on the final annual peak */
  capacity_charge_saving_eur: number;
  days: number;
  days_worse: number;
}

export interface BacktestResult {
  site_name: string;
  role: Role;
  start: string;
  end: string;
  generated_at: string;
  months: BacktestMonth[];
  totals: BacktestTotals;
  worst_month: { month: string; saving_eur: number };
  worst_day: { date: string; saving_eur: number };
  kpis: Record<string, number>;
  prices_source: string;
  /** plain-language caveats of the back-calculation */
  caveats?: { key: string; de: string; en: string }[];
  skipped_days?: unknown[];
  sources?: Record<string, string>;
  /** the engine's full totals (backtest/run.py) */
  totals_detail?: Record<string, unknown>;
  runtime_seconds?: number | null;
}

export interface BacktestJob {
  id: string;
  status: "queued" | "running" | "done" | "error";
  /** 0..1 */
  progress: number;
  result?: BacktestResult | null;
  error?: ApiErrorBody | null;
  created_at?: string;
  start?: string;
  end?: string;
  /** stored sample backtests: file name under reports/backtests */
  file?: string;
}

export interface LoadUploadSummary {
  rows: number;
  start: string;
  end: string;
  step_minutes: number;
  mean_kw: number;
  peak_kw: number;
  energy_mwh: number;
  column_used: string;
  unit_detected: "kW" | "kWh";
  input_unit?: string;
  peak_at?: string;
  annual_mwh?: number;
  days_covered?: number;
  gap_steps?: number;
  filled_steps?: number;
  gaps?: unknown[];
  warnings?: string[];
  /** German wording of `warnings` */
  warnings_de?: string[];
  backtest_start?: string;
  backtest_end?: string;
}

export interface LoadUploadResponse {
  summary: LoadUploadSummary;
  backtest_id: string;
}

// ---------------------------------------------------------------------------------------------
// GET /api/forecast
// ---------------------------------------------------------------------------------------------

export interface ForecastDay {
  date: string;
  min_p50: number;
  max_p50: number;
  likely_negative_hours: number;
  likely_negative_windows?: { start: string; end: string }[];
  best_window: { start: string; end: string; avg_p50: number } | null;
}

export interface ForecastResponse {
  generated_at: string;
  model: string;
  source: string;
  last_published_day?: string | null;
  t: string[];
  p10: Num[];
  p50: Num[];
  p90: Num[];
  prob_negative: Num[];
  lead_days: number[];
  daily: ForecastDay[];
}

// ---------------------------------------------------------------------------------------------
// GET /api/trust
// ---------------------------------------------------------------------------------------------

export interface FreshnessEntry {
  key: "prices" | "forecast" | "weather" | "references" | string;
  source: string;
  fetched_at: string | null;
  covers_until: string | null;
  status: "ok" | "stale" | "missing";
}

export interface CalibrationBin {
  from: number;
  to: number;
  predicted: number;
  observed: number;
  n: number;
}

export interface Calibration {
  period_start: string;
  period_end: string;
  n_hours: number;
  coverage_p10_p90: number;
  target_coverage: number;
  /** by lead-time bucket "d1", "d2_3", "d4_7" */
  mae_p50_eur_mwh: Record<string, number>;
  /** null while the forecast log covers less than a week / a day */
  mae_baseline_last_week_eur_mwh: number | null;
  mae_baseline_yesterday_eur_mwh: number | null;
  pr_auc_negative: Record<string, number>;
  negative_bins: CalibrationBin[];
  recent: { t: string[]; p50: Num[]; p10: Num[]; p90: Num[]; actual: Num[] };
  by_lead?: Record<string, unknown>[];
  forecasts_logged?: number;
}

export interface TrackRecordEntry {
  sample_id: string;
  label_de: string;
  label_en: string;
  role: Role;
  start: string;
  end: string;
  saving_eur: number;
  saving_pct: number | null;
  /** CHP rows: saving per kWh of CHP power, ct/kWh (a percentage of a near-zero net cost means nothing) */
  saving_ct_kwh?: number | null;
  days: number;
  days_worse: number;
}

export interface TrustResponse {
  generated_at: string;
  freshness: FreshnessEntry[];
  calibration: Calibration | null;
  backtests: TrackRecordEntry[];
  method_notes: string[];
  method_notes_de?: string[];
  licenses?: { source: string; license: string }[];
  rules_as_of?: string;
}
