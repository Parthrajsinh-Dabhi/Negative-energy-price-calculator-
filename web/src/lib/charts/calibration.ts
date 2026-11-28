/** Trust page: last week's forecast (P50 + band) against the real price. */
import type { EChartsOption } from "echarts";
import type { Calibration } from "../../api/types";
import type { Dict } from "../../i18n/de";
import { berlinHour, fmtTime, fmtWeekday, type Formatters, type Lang } from "../format";
import { col } from "../plan";
import { AXIS_LABEL, C } from "./palette";

export function buildCalibrationOption(cal: Calibration, t: Dict, f: Formatters, lang: Lang): EChartsOption {
  const r = cal.recent;
  const n = r.t.length;
  const p10 = col(r.p10, n);
  const p90 = col(r.p90, n);
  const clean = (v: number) => (Number.isFinite(v) ? v : null);
  return {
    animation: false,
    textStyle: { fontFamily: "Segoe UI, system-ui, sans-serif" },
    grid: { left: 52, right: 16, top: 20, bottom: 44 },
    legend: { bottom: 0, textStyle: { color: C.text }, data: [t.trust.actual, t.trust.predicted, t.trust.band] },
    xAxis: {
      type: "category",
      data: r.t,
      boundaryGap: false,
      axisTick: { show: false },
      axisLine: { lineStyle: { color: C.grid } },
      axisLabel: {
        ...AXIS_LABEL,
        interval: (i: number) => berlinHour(r.t[i] ?? "") === 12,
        formatter: (iso: string) => fmtWeekday(iso, lang, "short"),
      },
    },
    yAxis: {
      type: "value",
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
        const iso = r.t[i] ?? "";
        return [
          `<div style="font-weight:600">${fmtWeekday(iso, lang, "short")} ${fmtTime(iso, lang)}</div>`,
          `<div>${t.trust.actual}: <b>${f.price(r.actual[i] ?? null, 0)}</b></div>`,
          `<div>${t.trust.predicted}: ${f.price(r.p50[i] ?? null, 0)}</div>`,
        ].join("");
      },
    },
    series: [
      { name: "p10", type: "line", stack: "band", data: p10.map(clean), lineStyle: { opacity: 0 }, showSymbol: false, silent: true },
      {
        name: t.trust.band,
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
        name: t.trust.predicted,
        type: "line",
        data: col(r.p50, n).map(clean),
        showSymbol: false,
        lineStyle: { color: C.plan, width: 1.5, type: "dashed" },
        itemStyle: { color: C.plan },
      },
      {
        name: t.trust.actual,
        type: "line",
        data: col(r.actual, n).map(clean),
        showSymbol: false,
        lineStyle: { color: C.text, width: 2 },
        itemStyle: { color: C.text },
      },
    ],
  } as EChartsOption;
}
