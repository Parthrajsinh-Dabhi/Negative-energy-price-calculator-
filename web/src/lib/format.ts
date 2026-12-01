/**
 * Number, money, date and time formatting. German by default (de-DE: 1.234,56 €, 13:45), English uses
 * en-GB (1,234.56, 24-hour clock). All times are shown in Europe/Berlin, whatever the browser's zone.
 */
export type Lang = "de" | "en";

export const TZ = "Europe/Berlin";
export const LOCALE: Record<Lang, string> = { de: "de-DE", en: "en-GB" };

const numberCache = new Map<string, Intl.NumberFormat>();
const dateCache = new Map<string, Intl.DateTimeFormat>();

function nf(lang: Lang, opts: Intl.NumberFormatOptions): Intl.NumberFormat {
  const key = lang + JSON.stringify(opts);
  let f = numberCache.get(key);
  if (!f) {
    f = new Intl.NumberFormat(LOCALE[lang], opts);
    numberCache.set(key, f);
  }
  return f;
}

function df(lang: Lang, opts: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = lang + JSON.stringify(opts);
  let f = dateCache.get(key);
  if (!f) {
    f = new Intl.DateTimeFormat(LOCALE[lang], { timeZone: TZ, ...opts });
    dateCache.set(key, f);
  }
  return f;
}

const NA: Record<Lang, string> = { de: "k. A.", en: "n/a" };

/** Avoid "-0" after rounding. */
function clean(v: number, digits: number): number {
  const r = Number(v.toFixed(digits));
  return Object.is(r, -0) ? 0 : r;
}

export function fmtNumber(v: number | null | undefined, lang: Lang, digits = 0): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return NA[lang];
  return nf(lang, { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(clean(v, digits));
}

export interface EurOptions {
  digits?: number;
  /** show "+" for positive values */
  signed?: boolean;
}

/** 1419.3 -> "1.419 €" (de) / "€1,419" (en). */
export function fmtEur(v: number | null | undefined, lang: Lang, opts: EurOptions = {}): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return NA[lang];
  const digits = opts.digits ?? 0;
  return nf(lang, {
    style: "currency",
    currency: "EUR",
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    signDisplay: opts.signed ? "exceptZero" : "auto",
  }).format(clean(v, digits));
}

/** Price per MWh, 2 decimals: "118,40 €/MWh". */
export function fmtPrice(v: number | null | undefined, lang: Lang, digits = 2): string {
  return `${fmtNumber(v, lang, digits)} €/MWh`;
}

export function fmtUnit(v: number | null | undefined, unit: string, lang: Lang, digits = 0): string {
  return `${fmtNumber(v, lang, digits)} ${unit}`;
}

/** Fraction 0.7 -> "70 %" (de) / "70%" (en). */
export function fmtPercent(fraction: number | null | undefined, lang: Lang, digits = 0): string {
  if (fraction === null || fraction === undefined || !Number.isFinite(fraction)) return NA[lang];
  return nf(lang, { style: "percent", minimumFractionDigits: digits, maximumFractionDigits: digits }).format(fraction);
}

function parts(iso: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of df("en", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(iso))) {
    out[p.type] = p.value;
  }
  return out;
}

/** Local (Berlin) calendar date "YYYY-MM-DD" of a timestamp. */
export function berlinDate(iso: string): string {
  const p = parts(iso);
  return `${p.year}-${p.month}-${p.day}`;
}

/** Local (Berlin) hour + minute/60 of a timestamp, 0 <= h < 24. */
export function berlinHour(iso: string): number {
  const p = parts(iso);
  return Number(p.hour) + Number(p.minute) / 60;
}

/** "13:45" in Berlin time. */
export function fmtTime(iso: string, lang: Lang): string {
  return df(lang, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(iso));
}

/** End of a window: local midnight is written "24:00" (end of the previous day). */
export function fmtEndTime(iso: string, lang: Lang): string {
  const s = fmtTime(iso, lang);
  return s === "00:00" ? "24:00" : s;
}

/** Calendar date that a window END belongs to (midnight counts to the day before). */
export function endDate(iso: string): string {
  return fmtTime(iso, "de") === "00:00" ? berlinDate(new Date(Date.parse(iso) - 60_000).toISOString()) : berlinDate(iso);
}

export function fmtWeekday(iso: string, lang: Lang, style: "short" | "long" = "long"): string {
  const s = df(lang, { weekday: style }).format(new Date(iso));
  return style === "short" ? s.replace(/\.$/, "") : s;
}

/** "Sa., 28.11." (de) / "Sat 28 Nov" (en). */
export function fmtDateShort(iso: string, lang: Lang): string {
  return df(lang, { weekday: "short", day: "numeric", month: lang === "de" ? "2-digit" : "short" }).format(new Date(iso));
}

/** "Samstag, 28. November 2026". */
export function fmtDateLong(iso: string, lang: Lang): string {
  return df(lang, { weekday: "long", day: "numeric", month: "long", year: "numeric" }).format(new Date(iso));
}

/** "27.11.2026, 12:52". */
export function fmtDateTime(iso: string, lang: Lang): string {
  return df(lang, {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(new Date(iso));
}

/** "27.11.2026" from "YYYY-MM-DD" or an ISO timestamp. */
export function fmtDay(isoOrDate: string, lang: Lang): string {
  const iso = isoOrDate.length === 10 ? `${isoOrDate}T12:00:00Z` : isoOrDate;
  return df(lang, { day: "2-digit", month: "2-digit", year: "numeric" }).format(new Date(iso));
}

/** "Dez. 2025" / "Dec 2025" from "2025-12". */
export function fmtMonth(yyyymm: string, lang: Lang, style: "short" | "long" = "short"): string {
  return df(lang, { month: style, year: "numeric" }).format(new Date(`${yyyymm}-15T12:00:00Z`));
}

/** Duration in ms -> "3 Std. 12 Min." / "3 h 12 min"; days when >= 48 h. */
export function fmtDuration(ms: number, lang: Lang): string {
  const totalMin = Math.max(0, Math.round(ms / 60_000));
  const d = Math.floor(totalMin / 1440);
  const h = Math.floor((totalMin % 1440) / 60);
  const m = totalMin % 60;
  const u = lang === "de" ? { d: "Tg.", h: "Std.", m: "Min." } : { d: "d", h: "h", m: "min" };
  if (totalMin >= 2880) return `${d} ${u.d} ${h} ${u.h}`;
  const hours = Math.floor(totalMin / 60);
  if (hours === 0) return `${m} ${u.m}`;
  return `${hours} ${u.h} ${m} ${u.m}`;
}

/** "vor 5 Minuten" / "5 minutes ago". */
export function fmtRelative(iso: string, now: number, lang: Lang): string {
  const diffMin = Math.round((Date.parse(iso) - now) / 60_000);
  const rtf = new Intl.RelativeTimeFormat(LOCALE[lang], { numeric: "auto" });
  if (Math.abs(diffMin) < 60) return rtf.format(diffMin, "minute");
  const diffH = Math.round(diffMin / 60);
  if (Math.abs(diffH) < 48) return rtf.format(diffH, "hour");
  return rtf.format(Math.round(diffH / 24), "day");
}

/** Hour value 6.5 -> "06:30". */
export function fmtHourValue(h: number): string {
  const total = Math.round(h * 60);
  const hh = Math.floor(total / 60);
  const mm = total % 60;
  return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
}

/** Bound formatters for one language (used through the i18n context). */
export function formatters(lang: Lang) {
  return {
    num: (v: number | null | undefined, digits = 0) => fmtNumber(v, lang, digits),
    eur: (v: number | null | undefined, opts?: EurOptions) => fmtEur(v, lang, opts),
    price: (v: number | null | undefined, digits = 2) => fmtPrice(v, lang, digits),
    unit: (v: number | null | undefined, unit: string, digits = 0) => fmtUnit(v, unit, lang, digits),
    pct: (v: number | null | undefined, digits = 0) => fmtPercent(v, lang, digits),
    time: (iso: string) => fmtTime(iso, lang),
    endTime: (iso: string) => fmtEndTime(iso, lang),
    weekday: (iso: string, style: "short" | "long" = "long") => fmtWeekday(iso, lang, style),
    dateShort: (iso: string) => fmtDateShort(iso, lang),
    dateLong: (iso: string) => fmtDateLong(iso, lang),
    dateTime: (iso: string) => fmtDateTime(iso, lang),
    day: (iso: string) => fmtDay(iso, lang),
    month: (yyyymm: string, style: "short" | "long" = "short") => fmtMonth(yyyymm, lang, style),
    duration: (ms: number) => fmtDuration(ms, lang),
    relative: (iso: string, now: number) => fmtRelative(iso, now, lang),
    /** "02:00 bis 06:00" / "02:00 to 06:00" */
    span: (a: string, b: string) => (lang === "de" ? `${a} bis ${b}` : `${a} to ${b}`),
  };
}

export type Formatters = ReturnType<typeof formatters>;

/** Epoch ms of a Berlin wall-clock time on a local date (DST-aware). */
export function berlinLocalMs(day: string, hour: number, minute: number): number {
  const [y, mo, d] = day.split("-").map(Number);
  const guess = Date.UTC(y ?? 1970, (mo ?? 1) - 1, d ?? 1, hour, minute);
  // offset of Berlin at the guessed instant: wall clock there minus UTC
  const p = parts(new Date(guess).toISOString());
  const wall = Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), Number(p.hour), Number(p.minute));
  const first = guess - (wall - guess);
  const p2 = parts(new Date(first).toISOString());
  const wall2 = Date.UTC(Number(p2.year), Number(p2.month) - 1, Number(p2.day), Number(p2.hour), Number(p2.minute));
  return guess - (wall2 - first);
}
