/** CHP: subsidised KWKG hours used this year, the year-end projection and whether hours run short. */
import type { SubsidyStatus } from "../api/types";
import { useI18n } from "../i18n";
import { Card, CardTitle, cx } from "./ui";

export function KwkTracker({ subsidy }: { subsidy: SubsidyStatus }) {
  const { t, f } = useI18n();
  const cap = Math.max(1, subsidy.cap_hours);
  const usedPct = Math.min(100, (subsidy.used_ytd / cap) * 100);
  const projPct = Math.min(100, (subsidy.projected_year_end / cap) * 100);
  const scarce = subsidy.shadow_price_eur_mwh > 0;
  return (
    <Card>
      <CardTitle>{t.tomorrow.kwkTitle}</CardTitle>
      <p className="text-lg text-ink">
        <span className="font-semibold tabular-nums">{t.kwk.used(f.num(subsidy.used_ytd), f.num(subsidy.cap_hours))}</span>
        <span className="text-ink-muted"> · {t.kwk.projected(f.num(subsidy.projected_year_end))}</span>
      </p>
      <div
        className="relative mt-4 h-3 overflow-hidden rounded-full bg-paper-sunk"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={subsidy.cap_hours}
        aria-valuenow={subsidy.used_ytd}
        aria-label={t.kwk.used(f.num(subsidy.used_ytd), f.num(subsidy.cap_hours))}
      >
        <div className="absolute inset-y-0 left-0 bg-accent-soft" style={{ width: `${projPct}%` }} />
        <div className="absolute inset-y-0 left-0 bg-accent" style={{ width: `${usedPct}%` }} />
      </div>
      <div className="mt-1 flex justify-between text-xs text-ink-muted tabular-nums">
        <span>0 h</span>
        <span>{t.kwk.remaining(f.num(subsidy.remaining))}</span>
        <span>
          {t.kwk.capLabel} {f.num(subsidy.cap_hours)} h
        </span>
      </div>
      <p className={cx("mt-4 text-sm", scarce ? "text-warn" : "text-good")}>
        {scarce ? t.kwk.scarce(f.price(subsidy.shadow_price_eur_mwh)) : t.kwk.enough}
      </p>
    </Card>
  );
}
