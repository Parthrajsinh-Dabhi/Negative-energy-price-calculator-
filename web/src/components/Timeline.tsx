/** The Tomorrow timeline chart with its legend in words. */
import { useMemo } from "react";
import type { PlanResponse, Site } from "../api/types";
import { useI18n } from "../i18n";
import { buildTimeline } from "../lib/charts/timeline";
import { C } from "../lib/charts/palette";
import { EChart } from "./charts/EChart";
import { Card, CardTitle } from "./ui";

function Swatch({ color, dashed, hatched, label }: { color: string; dashed?: boolean; hatched?: boolean; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span
        aria-hidden="true"
        className="inline-block h-3 w-4 rounded-sm"
        style={
          dashed
            ? { borderTop: `2px dashed ${color}`, height: 0, marginTop: 2 }
            : hatched
              ? { background: `repeating-linear-gradient(45deg, ${color}88 0 3px, #ffffff 3px 5px)` }
              : { background: color }
        }
      />
      {label}
    </span>
  );
}

export function Timeline({ plan, site }: { plan: PlanResponse; site: Site | null }) {
  const { t, f, lang } = useI18n();
  const tl = useMemo(() => buildTimeline(plan, site, t, f, lang), [plan, site, t, f, lang]);
  return (
    <Card>
      <CardTitle hint={t.tomorrow.timelineHint}>{t.tomorrow.timelineTitle}</CardTitle>
      <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-soft">
        <Swatch color={C.price} label={t.timeline.price} />
        <Swatch color={C.cheap} label={t.timeline.cheap} />
        <Swatch color={C.negative} label={t.timeline.negative} />
        {plan.horizon.forecast_steps > 0 && <Swatch color={C.price} hatched label={t.common.forecast} />}
        <Swatch color={C.plan} label={t.timeline.plan} />
        <Swatch color={C.usual} dashed label={t.timeline.usual} />
        <Swatch color={C.limit} dashed label={`${t.timeline.min} / ${t.timeline.max}`} />
      </div>
      <div className="-mx-2">
        <EChart option={tl.option} height={tl.height} label={t.timeline.aria} />
      </div>
    </Card>
  );
}
