/** Monthly savings bars of a back-calculation (red when the plan was worse in a month). */
import type { EChartsOption } from "echarts";
import type { BacktestMonth } from "../../api/types";
import { fmtMonth, type Formatters, type Lang } from "../format";
import { AXIS_LABEL, C } from "./palette";

export function buildBacktestOption(months: BacktestMonth[], label: string, f: Formatters, lang: Lang): EChartsOption {
  return {
    animation: false,
    textStyle: { fontFamily: "Segoe UI, system-ui, sans-serif" },
    grid: { left: 72, right: 12, top: 16, bottom: 32 },
    xAxis: {
      type: "category",
      data: months.map((m) => fmtMonth(m.month, lang)),
      axisTick: { show: false },
      axisLine: { lineStyle: { color: C.grid } },
      axisLabel: { ...AXIS_LABEL, hideOverlap: true },
    },
    yAxis: {
      type: "value",
      axisLabel: { ...AXIS_LABEL, formatter: (v: number) => f.eur(v) },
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
        const m = first ? months[first.dataIndex] : undefined;
        return m
          ? `<div style="font-weight:600">${fmtMonth(m.month, lang, "long")}</div><div>${label}: <b>${f.eur(m.saving_eur)}</b></div>`
          : "";
      },
    },
    series: [
      {
        name: label,
        type: "bar",
        barMaxWidth: 36,
        data: months.map((m) => ({
          value: m.saving_eur,
          itemStyle: {
            color: m.saving_eur >= 0 ? C.plan : C.negative,
            borderRadius: m.saving_eur >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4],
          },
        })),
      },
    ],
  } as EChartsOption;
}
