/**
 * Fahrplan export: one row per 15-minute step with price, forecast flag and the planned (and usual)
 * power per asset. German files use ";" and decimal comma (Excel de-DE), English files "," and ".".
 */
import type { PlanResponse, Site } from "../api/types";
import type { Dict } from "../i18n/de";
import { berlinDate, fmtEndTime, fmtTime, type Lang } from "./format";
import { STEP_MS, col, planAssets } from "./plan";

interface Column {
  header: string;
  values: (i: number) => string;
}

function quote(v: string, sep: string): string {
  return v.includes(sep) || v.includes('"') || v.includes("\n") ? `"${v.replace(/"/g, '""')}"` : v;
}

export function fahrplanCsv(plan: PlanResponse, site: Site | null, t: Dict, lang: Lang): string {
  const sep = lang === "de" ? ";" : ",";
  const num = (v: number, digits: number): string => {
    if (!Number.isFinite(v)) return "";
    const s = v.toFixed(digits);
    return lang === "de" ? s.replace(".", ",") : s;
  };
  const { series } = plan;
  const series2 = (side: "plan" | "baseline", name: string) => col(series[side][name], series.t.length);
  const kwCol = (header: string, side: "plan" | "baseline", name: string): Column => {
    const v = series2(side, name);
    return { header, values: (i) => num(v[i] ?? Number.NaN, 1) };
  };
  const dayFmt = (iso: string) => {
    const [y, m, d] = berlinDate(iso).split("-");
    return lang === "de" ? `${d}.${m}.${y}` : `${y}-${m}-${d}`;
  };
  const price = col(series.price, series.t.length);
  const cols: Column[] = [
    { header: t.csv.date, values: (i) => dayFmt(series.t[i] ?? "") },
    { header: t.csv.from, values: (i) => fmtTime(series.t[i] ?? "", lang) },
    {
      header: t.csv.to,
      values: (i) => fmtEndTime(new Date(Date.parse(series.t[i] ?? "") + STEP_MS).toISOString(), lang),
    },
    { header: t.csv.price, values: (i) => num(price[i] ?? Number.NaN, 2) },
    { header: t.csv.isForecast, values: (i) => (series.is_forecast[i] ? t.csv.yes : t.csv.no) },
  ];
  if (plan.role === "chp") {
    cols.push(kwCol(`${t.csv.chpKw} (${t.csv.plan})`, "plan", "chp__p_el_kw"));
    cols.push(kwCol(`${t.csv.chpKw} (${t.csv.usual})`, "baseline", "chp__p_el_kw"));
    cols.push(kwCol(`${t.csv.boilerKw} (${t.csv.plan})`, "plan", "boiler__q_kw_th"));
    const hasEboiler = site?.role === "chp" ? !!site.eboiler : col(series.plan["eboiler__p_kw"]).some((v) => v > 0);
    if (hasEboiler) cols.push(kwCol(`${t.csv.eboilerKw} (${t.csv.plan})`, "plan", "eboiler__p_kw"));
    cols.push(kwCol(`${t.csv.storageKwh} (${t.csv.plan})`, "plan", "storage__level_kwh"));
  } else {
    for (const a of planAssets(plan, site, t.lang.code)) {
      cols.push(kwCol(`${a.name} kW (${t.csv.plan})`, "plan", `${a.id}__p_kw`));
      cols.push(kwCol(`${a.name} kW (${t.csv.usual})`, "baseline", `${a.id}__p_kw`));
    }
    cols.push(kwCol(`${t.csv.gridKw} (${t.csv.plan})`, "plan", "grid_import_kw"));
  }
  const lines = [cols.map((c) => quote(c.header, sep)).join(sep)];
  for (let i = 0; i < series.t.length; i++) lines.push(cols.map((c) => quote(c.values(i), sep)).join(sep));
  return `${lines.join("\r\n")}\r\n`;
}

/** File name for the export, by the first day of the plan. */
export function fahrplanFilename(plan: PlanResponse, t: Dict): string {
  return t.csv.filename(berlinDate(plan.horizon.start));
}

/** Let the browser save a text file. CSV gets a UTF-8 BOM so Excel reads umlauts correctly. */
export function downloadText(filename: string, text: string, mime = "text/csv;charset=utf-8"): void {
  const bom = mime.startsWith("text/csv") ? "\uFEFF" : "";
  const blob = new Blob([bom + text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
