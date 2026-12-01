/**
 * The Tomorrow timeline: one shared time axis, stacked panels.
 *   1. 15-min price bars (negative red, cheap green, forecast lighter + hatched, P10-P90 band)
 *   2. one lane per asset: plan as solid blocks, usual schedule as a dashed outline
 *   3. buffer / heat-store level, plan vs usual, with min/max limits
 *   4. consumer: grid import plan vs usual with the annual-peak line
 */
import type { EChartsOption } from "echarts";
import type { Guarantee, PlanResponse, Site } from "../../api/types";
import type { Dict } from "../../i18n/de";
import { berlinHour, fmtTime, fmtWeekday, type Formatters, type Lang } from "../format";
import { col, planAssets } from "../plan";
import { AXIS_LABEL, C, FORECAST_DECAL } from "./palette";

type Obj = Record<string, unknown>;

interface Panel {
  key: string;
  title: string;
  unit: string;
  height: number;
  series: Obj[];
  yMin?: number;
  yMax?: number;
}

export interface Timeline {
  option: EChartsOption;
  height: number;
  panels: string[];
}

const TOP = 34;
const GAP = 40;
const BOTTOM = 34;

/** Price below this quantile of the horizon counts as "cheap". */
export const CHEAP_QUANTILE = 0.25;

export function quantile(values: number[], q: number): number {
  const v = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!v.length) return Number.NaN;
  const pos = (v.length - 1) * q;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return (v[lo] as number) + ((v[hi] as number) - (v[lo] as number)) * (pos - lo);
}

/** Colour of one price bar. */
export function priceColor(price: number, cheapBelow: number): string {
  if (price < 0) return C.negative;
  if (price <= cheapBelow) return C.cheap;
  return C.price;
}

function findGuarantee(plan: PlanResponse, key: string, assetId?: string): Guarantee | undefined {
  return plan.answer.guarantees.find((g) => g.key === key && (assetId === undefined || g.params.asset_id === assetId));
}

const numParam = (g: Guarantee | undefined, k: string): number | undefined => {
  const v = g?.params[k];
  return typeof v === "number" ? v : undefined;
};

/** Round an axis maximum up to a readable value: 8,944 -> 9,000; 676 -> 700. */
function niceCeil(v: number): number {
  if (!(v > 0)) return v;
  const step = 10 ** Math.floor(Math.log10(v)) / 2;
  return Math.ceil(v / step) * step;
}

function limitLines(min: number | undefined, max: number | undefined, t: Dict): Obj | undefined {
  const data: Obj[] = [];
  if (min !== undefined) data.push({ yAxis: min, name: t.timeline.min, label: { formatter: t.timeline.min } });
  if (max !== undefined) data.push({ yAxis: max, name: t.timeline.max, label: { formatter: t.timeline.max } });
  if (!data.length) return undefined;
  return {
    symbol: "none",
    silent: true,
    lineStyle: { color: C.limit, type: "dashed", width: 1 },
    label: { position: "insideEndTop", color: C.limit, fontSize: 10 },
    data,
  };
}

function planUsualPair(name: string, planVals: number[], usualVals: number[], t: Dict, asBars: boolean): Obj[] {
  const plan: Obj = asBars
    ? {
        name: `${name} (${t.timeline.plan})`,
        type: "bar",
        data: planVals.map((v) => (Number.isFinite(v) ? v : null)),
        barCategoryGap: "0%",
        barGap: "-100%",
        itemStyle: { color: C.plan },
        emphasis: { disabled: true },
      }
    : {
        name: `${name} (${t.timeline.plan})`,
        type: "line",
        data: planVals.map((v) => (Number.isFinite(v) ? v : null)),
        showSymbol: false,
        lineStyle: { color: C.plan, width: 2 },
        itemStyle: { color: C.plan },
        areaStyle: { color: C.planSoft },
      };
  const usual: Obj = {
    name: `${name} (${t.timeline.usual})`,
    type: "line",
    step: asBars ? "start" : undefined,
    data: usualVals.map((v) => (Number.isFinite(v) ? v : null)),
    showSymbol: false,
    lineStyle: { color: C.usual, width: 1.5, type: "dashed" },
    itemStyle: { color: C.usual },
    z: 5,
  };
  return [plan, usual];
}

export function buildTimeline(plan: PlanResponse, site: Site | null, t: Dict, f: Formatters, lang: Lang): Timeline {
  const { series } = plan;
  const n = series.t.length;
  const price = col(series.price, n);
  const p10 = col(series.price_p10, n);
  const p90 = col(series.price_p90, n);
  const cheapBelow = quantile(price, CHEAP_QUANTILE);
  const fcStart = series.is_forecast.findIndex(Boolean);

  const panels: Panel[] = [];

  // 1. price
  const priceSeries: Obj[] = [
    {
      name: t.timeline.price,
      type: "bar",
      barCategoryGap: "12%",
      data: price.map((p, i) => ({
        value: Number.isFinite(p) ? p : null,
        itemStyle: {
          color: priceColor(p, cheapBelow),
          opacity: series.is_forecast[i] ? 0.5 : 1,
          decal: series.is_forecast[i] ? FORECAST_DECAL : undefined,
          borderRadius: p < 0 ? [0, 0, 2, 2] : [2, 2, 0, 0],
        },
      })),
      emphasis: { disabled: true },
      markLine:
        fcStart > 0
          ? {
              symbol: "none",
              silent: true,
              lineStyle: { color: C.muted, type: "solid", width: 1 },
              label: { formatter: t.timeline.forecastFrom, position: "insideEndTop", color: C.text, fontSize: 11 },
              data: [{ xAxis: fcStart }],
            }
          : undefined,
    },
  ];
  if (p10.some(Number.isFinite)) {
    priceSeries.push(
      {
        name: "p10",
        type: "line",
        stack: "band",
        data: p10.map((v) => (Number.isFinite(v) ? v : null)),
        lineStyle: { opacity: 0 },
        showSymbol: false,
        silent: true,
        tooltip: { show: false },
      },
      {
        name: t.timeline.band,
        type: "line",
        stack: "band",
        data: p90.map((v, i) => (Number.isFinite(v) && Number.isFinite(p10[i] ?? Number.NaN) ? v - (p10[i] as number) : null)),
        lineStyle: { opacity: 0 },
        areaStyle: { color: C.band },
        showSymbol: false,
        silent: true,
      },
    );
  }
  panels.push({ key: "price", title: t.timeline.price, unit: t.timeline.priceUnit, height: 150, series: priceSeries });

  // 2. lanes
  if (plan.role === "chp") {
    const lane = (key: string, title: string, c: string, max?: number) =>
      panels.push({
        key,
        title,
        unit: "kW",
        height: 46,
        yMin: 0,
        yMax: max,
        series: planUsualPair(title, col(series.plan[c], n), col(series.baseline[c], n), t, true),
      });
    const s = site?.role === "chp" ? site : null;
    lane("chp", t.timeline.chp, "chp__p_el_kw", s?.chp.p_el_max_kw);
    lane("boiler", t.timeline.boiler, "boiler__q_kw_th", s?.boiler.q_max_kw_th);
    const hasEboiler = s ? !!s.eboiler : col(series.plan["eboiler__p_kw"], n).some((v) => v > 0);
    if (hasEboiler) lane("eboiler", t.timeline.eboiler, "eboiler__p_kw", s?.eboiler?.p_max_kw);
  } else {
    const consumerSite = site?.role === "consumer" ? site : null;
    for (const a of planAssets(plan, site, t.lang.code)) {
      const model = consumerSite?.assets.find((x) => x.id === a.id);
      panels.push({
        key: `lane_${a.id}`,
        title: a.name,
        unit: "kW",
        height: 46,
        yMin: 0,
        yMax: model?.p_max_kw,
        series: planUsualPair(a.name, col(series.plan[`${a.id}__p_kw`], n), col(series.baseline[`${a.id}__p_kw`], n), t, true),
      });
    }
  }

  // 3. levels
  if (plan.role === "chp") {
    const g = findGuarantee(plan, "storage_within");
    const pair = planUsualPair(t.timeline.storage, col(series.plan["storage__level_kwh"], n), col(series.baseline["storage__level_kwh"], n), t, false);
    const lines = limitLines(numParam(g, "min"), numParam(g, "max"), t);
    if (lines && pair[0]) pair[0].markLine = lines;
    panels.push({ key: "storage", title: t.timeline.storage, unit: "kWh", height: 120, yMin: 0, series: pair });
  } else {
    for (const a of planAssets(plan, site, t.lang.code)) {
      const g = findGuarantee(plan, "buffer_within", a.id);
      const unit = typeof g?.params.unit === "string" ? g.params.unit : "";
      const title = `${a.name}: ${t.timeline.level}`;
      const pair = planUsualPair(title, col(series.plan[`${a.id}__level`], n), col(series.baseline[`${a.id}__level`], n), t, false);
      const lines = limitLines(numParam(g, "min"), numParam(g, "max"), t);
      if (lines && pair[0]) pair[0].markLine = lines;
      panels.push({ key: `level_${a.id}`, title, unit, height: 110, yMin: 0, series: pair });
    }
    if (site?.role === "consumer" && site.battery) {
      const pair = planUsualPair(t.timeline.battery, col(series.plan["battery__soc_kwh"], n), col(series.baseline["battery__soc_kwh"], n), t, false);
      panels.push({ key: "battery", title: t.timeline.battery, unit: "kWh", height: 90, yMin: 0, series: pair });
    }
    // 4. grid import with the peak line
    const g = findGuarantee(plan, "no_new_peak");
    const peak = numParam(g, "current_peak_kw") ?? (site?.role === "consumer" ? site.tariff.current_annual_peak_kw : undefined);
    const pair = planUsualPair(t.timeline.gridImport, col(series.plan["grid_import_kw"], n), col(series.baseline["grid_import_kw"], n), t, false);
    if (peak !== undefined && pair[0]) {
      pair[0].areaStyle = undefined;
      pair[0].markLine = {
        symbol: "none",
        silent: true,
        lineStyle: { color: C.limit, type: "dashed", width: 1 },
        label: { formatter: t.timeline.peakLine(f.unit(peak, "kW")), position: "insideEndTop", color: C.limit, fontSize: 10 },
        data: [{ yAxis: peak }],
      };
    }
    panels.push({ key: "import", title: t.timeline.gridImport, unit: "kW", height: 120, series: pair, yMax: peak ? niceCeil(peak * 1.04) : undefined });
  }

  // layout
  const categories = series.t;
  const grids: Obj[] = [];
  const xAxes: Obj[] = [];
  const yAxes: Obj[] = [];
  const allSeries: Obj[] = [];
  let top = TOP;
  const last = panels.length - 1;
  const labelInterval = (i: number) => {
    const iso = categories[i];
    if (!iso) return false;
    const h = berlinHour(iso);
    return Math.abs(h % 6) < 1e-9;
  };
  panels.forEach((p, k) => {
    grids.push({ left: 64, right: 18, top, height: p.height, containLabel: false });
    xAxes.push({
      type: "category",
      gridIndex: k,
      data: categories,
      boundaryGap: true,
      axisTick: { show: false },
      axisLine: { lineStyle: { color: C.grid } },
      axisLabel: {
        show: k === last || k === 0,
        ...AXIS_LABEL,
        interval: (i: number) => labelInterval(i),
        formatter: (iso: string) => {
          const time = fmtTime(iso, lang);
          return time === "00:00" ? `${fmtWeekday(iso, lang, "short")} ${time}` : time;
        },
      },
      splitLine: { show: true, interval: (i: number) => labelInterval(i), lineStyle: { color: C.grid } },
    });
    yAxes.push({
      type: "value",
      gridIndex: k,
      name: p.unit ? `${p.title} (${p.unit})` : p.title,
      nameLocation: "end",
      nameGap: 10,
      nameTextStyle: { align: "left", color: C.text, fontSize: 12, fontWeight: 600, padding: [0, 0, 0, -56] },
      min: p.yMin,
      max: p.yMax,
      splitNumber: p.height < 60 ? 1 : 3,
      axisLabel: { ...AXIS_LABEL, formatter: (v: number) => f.num(v) },
      splitLine: { lineStyle: { color: C.grid } },
    });
    for (const s of p.series) allSeries.push({ ...s, xAxisIndex: k, yAxisIndex: k });
    top += p.height + GAP;
  });
  const height = top - GAP + BOTTOM;

  const option = {
    animation: false,
    aria: { enabled: true, decal: { show: false } },
    textStyle: { fontFamily: "Segoe UI, system-ui, sans-serif" },
    grid: grids,
    xAxis: xAxes,
    yAxis: yAxes,
    series: allSeries,
    axisPointer: { link: [{ xAxisIndex: "all" }], lineStyle: { color: C.muted } },
    tooltip: {
      trigger: "axis",
      confine: true,
      backgroundColor: "#ffffff",
      borderColor: C.grid,
      textStyle: { color: C.text, fontSize: 12 },
      formatter: (params: unknown) => tooltipHtml(params, plan, t, f, lang),
    },
  } as EChartsOption;
  return { option, height, panels: panels.map((p) => p.key) };
}

function tooltipHtml(params: unknown, plan: PlanResponse, t: Dict, f: Formatters, lang: Lang): string {
  const list = Array.isArray(params) ? (params as { dataIndex: number; seriesName: string; value: unknown; color: string }[]) : [];
  const first = list[0];
  if (!first) return "";
  const i = first.dataIndex;
  const iso = plan.series.t[i] ?? "";
  const fc = plan.series.is_forecast[i];
  const price = plan.series.price[i];
  const rows = [
    `<div style="font-weight:600;margin-bottom:4px">${fmtWeekday(iso, lang, "short")} ${fmtTime(iso, lang)}${fc ? ` (${t.common.forecast})` : ""}</div>`,
    `<div>${t.timeline.price}: <b>${f.price(price ?? null)}</b></div>`,
  ];
  const lo = plan.series.price_p10?.[i];
  const hi = plan.series.price_p90?.[i];
  if (fc && typeof lo === "number" && typeof hi === "number") rows.push(`<div style="color:${C.muted}">${t.timeline.band}: ${f.span(f.num(lo), f.num(hi))}</div>`);
  for (const p of list) {
    if (p.seriesName === t.timeline.price || p.seriesName === "p10" || p.seriesName === t.timeline.band) continue;
    const v = typeof p.value === "number" ? p.value : null;
    rows.push(`<div>${p.seriesName}: ${f.num(v)}</div>`);
  }
  return rows.join("");
}
