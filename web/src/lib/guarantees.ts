/** Plain-language labels of the plan's guarantees (answer.guarantees). */
import type { Guarantee, Role } from "../api/types";
import type { Dict } from "../i18n/de";
import type { Formatters } from "./format";

const num = (v: unknown): number => (typeof v === "number" ? v : Number.NaN);
const str = (v: unknown): string => (typeof v === "string" ? v : "");

export function guaranteeLabel(g: Guarantee, role: Role, t: Dict, f: Formatters): string {
  const p = g.params;
  const tg = t.guarantee;
  switch (g.key) {
    case "no_new_peak":
      return g.ok ? tg.noNewPeak : tg.newPeak(f.unit(num(p.peak_kw), "kW"), f.unit(num(p.current_peak_kw), "kW"));
    case "buffer_within": {
      const noun = tg.bufferNoun[str(p.kind)] ?? tg.bufferNoun.other ?? "";
      const min = f.num(num(p.min));
      const max = f.unit(num(p.max), str(p.unit));
      return g.ok ? tg.bufferWithin(noun, min, max) : tg.bufferOutside(noun, min, max);
    }
    case "storage_within": {
      const min = f.num(num(p.min));
      const max = f.unit(num(p.max), str(p.unit) || "kWh");
      return g.ok ? tg.storageWithin(min, max) : tg.storageOutside(min, max);
    }
    case "heat_covered":
      return g.ok ? tg.heatCovered : tg.heatMissing(f.unit(num(p.unmet_kwh_th), "kWh"));
    case "high_load_avoided":
      return g.ok ? tg.highLoadOk : tg.highLoadFail;
    case "same_output_as_usual":
      if (role === "chp") return g.ok ? tg.sameOutputChp : tg.lessOutputChp;
    {
      const name = (t.lang.code === "de" && str(p.asset_name_de)) || str(p.asset_name);
      return g.ok ? tg.sameOutputConsumer(name) : tg.lessOutputConsumer(name);
    }
    default:
      return tg.unknown(g.key);
  }
}
