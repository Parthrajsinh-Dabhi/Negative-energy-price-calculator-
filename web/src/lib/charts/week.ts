/** Week-ahead band chart: P50 line, P10-P90 band, zero line; negative stretches shaded red. */
import type { EChartsOption } from "echarts";
import type { ForecastResponse } from "../../api/types";
import type { Dict } from "../../i18n/de";
import { berlinHour, fmtTime, fmtWeekday, type Formatters, type Lang } from "../format";
import { col } from "../plan";
import { AXIS_LABEL, C } from "./palette";

/** Index ranges [start, end] where the P50 is below zero. */
export function negativeStretches(p50: number[]): [number, number][] {
  const out: [number, number][] = [];
  let s = -1;
  p50.forEach((v, i) => {
    if (v < 0 && s < 0) s = i;
    if (!(v < 0) && s >= 0) {
      out.push([s, i]);
      s = -1;
    }
  });
  if (s >= 0) out.push([s, p50.length - 1]);
  return out;
}

export function buildWeekOption(fc: ForecastResponse, t: Dict, f: Formatters, lang: Lang): EChartsOption {
  const n = fc.t.length;
  const p10 = col(fc.p10, n);
  const p50 = col(fc.p50, n);
  const p90 = col(fc.p90, n);
  const clean = (v: number) => (Number.isFinite(v) ? v : null);
  return {
    animation: false,
    textStyle: { fontFamily: "Segoe UI, system-ui, sans-serif" },
    grid: { left: 52, right: 16, top: 28, bottom: 44 },
    legend: { bottom: 0, itemWidth: 18, textStyle: { color: C.text }, data: [t.week.p50, t.week.p10p90] },
    xAxis: {
      type: "category",
      data: fc.t,
      boundaryGap: false,
      axisTick: { show: false },
      axisLine: { lineStyle: { color: C.grid } },
      axisLabel: {
        ...AXIS_LABEL,
        interval: (i: number) => berlinHour(fc.t[i] ?? "") === 12,
        formatter: (iso: string) => fmtWeekday(iso, lang, "short"),
      },
      splitLine: { show: true, interval: (i: number) => berlinHour(fc.t[i] ?? "") === 0, lineStyle: { color: C.grid } },
    },
    yAxis: {
      type: "value",
      name: "€/MWh",
      nameTextStyle: { color: C.text, align: "left", padding: [0, 0, 0, -40] },
      axisLabel: { ...AXIS_LABEL, formatter: (v: number) => f.num(v) },
      splitLine: { lineStyle: { color: C.grid } },
    },
    tooltip: {
      trigger: "axis",
      confine: true,
      backgroundColor: "#ffffff",
      borderColor: C.grid,
      textStyle: { color: C.text, fontSize: 12 },
      formatter: (params: unknown) => {
        const first = Array.isArray(params) ? (params[0] as { dataIndex: number } | undefined) : undefined;
        if (!first) return "";
        const i = first.dataIndex;
        const iso = fc.t[i] ?? "";
        return [
          `<div style="font-weight:600">${fmtWeekday(iso, lang, "short")} ${fmtTime(iso, lang)}</div>`,
          `<div>${t.week.p50}: <b>${f.price(p50[i] ?? null, 0)}</b></div>`,
          `<div style="color:${C.muted}">${t.week.p10p90}: ${f.span(f.num(p10[i] ?? null), f.num(p90[i] ?? null))}</div>`,
        ].join("");
      },
    },
    series: [
      { name: "p10", type: "line", stack: "band", data: p10.map(clean), lineStyle: { opacity: 0 }, showSymbol: false, silent: true },
      {
        name: t.week.p10p90,
        type: "line",
        stack: "band",
        data: p90.map((v, i) => clean(v - (p10[i] ?? Number.NaN))),
        lineStyle: { opacity: 0 },
        areaStyle: { color: C.band },
        itemStyle: { color: C.band },
        showSymbol: false,
        silent: true,
      },
      {
        name: t.week.p50,
        type: "line",
        data: p50.map(clean),
        showSymbol: false,
        lineStyle: { color: C.plan, width: 2 },
        itemStyle: { color: C.plan },
        markLine: {
          symbol: "none",
          silent: true,
          label: { show: false },
          lineStyle: { color: C.axis, width: 1, type: "solid" },
          data: [{ yAxis: 0 }],
        },
        markArea: {
          silent: true,
          itemStyle: { color: "rgba(220,38,38,0.08)" },
          data: negativeStretches(p50).map(([a, b]) => [{ xAxis: a }, { xAxis: b }]),
        },
      },
    ],
  } as EChartsOption;
}
