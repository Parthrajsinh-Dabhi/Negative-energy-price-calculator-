# Backtest summary (Rückrechnung), five sample sites, 2025-01-01 to 2026-11-26

Every local day was planned on that day's published day-ahead prices (Energy-Charts, DE-LU; hourly prices
before 1 Oct 2025 apply to their four quarter-hours, 15-minute prices from then on) and compared with the
site's usual operation on the same day. Plan and usual operation each carry their own state from day to day
(fill levels, battery, heat store, CHP on/off, KWKG hours used, annual peak). CHP sites use measured hourly
temperature for Nürnberg (Open-Meteo). Produced with
`python -m backtest.run --site <site> --start 2025-01-01 --end 2026-11-27`. All 695 days ran for every site:
no skipped days, no fallback days, no relaxed targets, no clipped levels, no typical-weather days.

**Kurzfassung:** Mit dem Plan wären an allen fünf Beispielstandorten in jedem einzelnen Monat Kosten gespart
worden, zusammen rund 766.000 € in knapp zwei Jahren. Einzelne Tage waren teurer als üblich; das sind Tage,
an denen der Plan bewusst die Jahreshöchstlast niedrig hält oder KWK-Zuschlagsstunden für später aufspart.
Die Zahlen gelten für Beispielanlagen und mit Kenntnis der veröffentlichten Tagespreise (siehe Hinweise).

## Result

| Site | Days | Usual € | Plan € | Saving € | Saving % | Worst month | Days plan worse | Key KPI |
|---|---:|---:|---:|---:|---:|---|---:|---|
| cement_mill | 695 | 16,165,572 | 15,908,399 | 257,173 | 1.6 % | 2026-07 (+3,690 €) | 0 | Mill power at 82.8 instead of 102.6 €/MWh spot (−19 %); 35 % of mill energy moved |
| cold_store | 695 | 1,300,610 | 1,222,080 | 78,530 | 6.0 % | 2025-12 (+1,217 €) | 162 | Spot price of compressors 106.7 → 93.9 €/MWh; annual peak 620 → 463 kW |
| ev_depot | 695 | 808,177 | 727,718 | 80,459 | 10.0 % | 2026-02 (+1,287 €) | 12 | Charging at 108.2 instead of 148.4 €/MWh; annual peak 750 → 477 kW (2025) / 392 kW (2026) |
| chp_1mw | 695 | 10,377 | −165,320 | 175,697 | n/a ¹ | 2026-01 (+479 €) | 25 | 1.97 ct saved per kWh of CHP electricity; CHP sale price 110.2 → 131.7 €/MWh |
| chp_eboiler | 695 | 1,831,666 | 1,657,186 | 174,479 | 9.5 % | 2025-02 (+399 €) | 10 | 1.90 ct saved per kWh of CHP electricity; 770 MWh of heat from the e-boiler |

- Euro amounts are totals over the 695 days. Consumer sites: electricity bill incl. grid fees, levies and the
  capacity charge (Leistungspreis, counted once per calendar year on the year's peak, pro rata for 2026).
  CHP sites: net operating cost = gas + CO₂ + start wear + power bought − power sold − KWKG surcharge − value
  of power used on site. A negative number is a net income.
- Saving % = saving / usual €. ¹ For chp_1mw the usual net cost is close to zero (sales almost pay for the gas),
  so a percentage is meaningless; the saving is 10.8 % of the usual gross costs (gas, CO₂, starts: 1.63 M€).
- Worst month = month with the smallest saving (daily costs; the consumer capacity charge is yearly and not in
  the months). No site has a month in which the plan was worse.
- Per year the savings are steady: cement 127,946 € (2025) / 129,227 € (2026, to 26 Nov), cold store
  22,788 / 24,420 € plus 16,450 / 14,873 € capacity charge, EV depot 30,214 / 38,305 € plus 5,470 / 6,471 €,
  CHP 1 MW 84,269 / 91,428 €, CHP + e-boiler 81,736 / 92,743 €.

## What the plan does, site by site

**Cement plant (raw mill + silo).** The 2 MW raw mill grinds the same 1,500 t a day, but in the cheapest hours
instead of fixed 06:00 to 21:00, using the silo as the buffer. That saves about 370 € a day on the 70 % of power
bought at spot prices; 32,160 € of extra start wear is already deducted. The percentage is small (1.6 %) because
the kiln and the rest of the plant (8.4 MW) cannot move, and the peak stays where it was.

**Cold store.** The compressors cool the goods a little further when power is cheap and coast when it is dear,
always staying within −24 to −20 °C. About 60 % of the saving is cheaper energy (47,207 €) and 40 % a lower
annual peak (31,323 € capacity charge). The 162 "worse" days (−5,434 € in total, at most −142 € on one day)
are days on which the plan spreads cooling out to stay below its annual peak of 463 kW; that pays off in the
capacity charge.

**EV depot.** The vans are charged overnight in the cheapest quarter-hours instead of at full power from 18:00,
and the small battery shaves the remaining peak. Each morning the vans hold at least as much energy as with
the usual charging. The 12 worse days (at most
−61 €) are days on which keeping the annual peak low cost a little more energy; the lower peak saves 11,940 €.

**CHP 1 MWel (district heating, all power sold).** The plan runs the engine in expensive hours and fills the
heat store, and lets the gas boiler cover heat in cheap or negative hours instead of producing power nobody
pays for. It produces 9 % less power (8,929 vs 9,796 MWh) but sells it at 131.7 instead of 110.2 €/MWh, and
starts the engine 1,001 instead of 1,809 times. The 25 worse days (−1,127 € in total) are days on which the plan
holds back KWKG surcharge hours for later in the year; both operations use the full 6,800 surcharge hours in
the end (3,500 h in 2025, 3,300 h in 2026).

**CHP 1 MWel + 1 MW e-boiler (factory, power used on site first).** Here the value comes mainly from using CHP
power in the factory at the right times (+119,804 €) and from burning less gas (+99,576 € gas and CO₂), while
the e-boiler turns 770 MWh of cheap or negative-price power into heat. The plan gives up 34,121 € of KWKG
surcharge (fewer fed-in kWh) and 10,739 € of power sales, because self-use is worth more. The 10 worse days are
small (−196 € in total).

## CHP sanity check against e2m (~0.7 ct per flexible kWh)

e2m (Energy2market) reports an average extra revenue of about 0.7 ct per flexibly generated kWh for the plants
it markets (topagrar). Our figures for the 1 MW district-heating CHP:

| Measure | 2025 | 2026 (to 26 Nov) | Whole period |
|---|---:|---:|---:|
| Total saving per kWh of CHP electricity (plan volume) | 1.80 ct | 2.15 ct | 1.97 ct |
| Total saving per kWh of CHP electricity (usual volume) | 1.59 ct | 2.03 ct | 1.79 ct |
| Higher sale price per kWh sold (plan − usual realised price) | 1.91 ct | 2.33 ct | 2.16 ct |
| Extra power revenue only, per kWh of usual volume | 0.60 ct | 1.45 ct | 0.99 ct |
| Day-ahead baseload average for comparison | 89.3 €/MWh | 123.8 €/MWh | |

Our result is about 2.5 to 3 times e2m's average. We think that is plausible as an upper bound, but it is not the
same thing, for these reasons:

1. **Perfect knowledge of the day's prices.** The backtest plans each day knowing the published prices. A CHP's
   power is sold in that very auction, so its schedule or bids have to be fixed before the prices are known.
   e2m's 0.7 ct is revenue actually achieved with forecasts; ours is what full knowledge would have allowed.
2. **A weaker comparison point.** Our "usual operation" is heat-led with no price signal at all: it runs through
   negative hours and starts 1,809 times. e2m compares with plants that are already marketed, typically biogas
   plants that would otherwise run steadily.
3. **Not only timing.** A biogas plant must burn its gas sooner or later, so it can only move generation. Our
   gas-fired CHP has a boiler and can simply not run when power is cheap: about 66,000 € of the saving
   (≈ 0.7 ct per kWh) is gas and CO₂ not burned in the engine (net of the extra boiler gas), and 12,120 € is fewer
   starts. Only the extra power revenue (0.99 ct per kWh over the period, 0.60 ct in 2025) comes close to what
   e2m measures, and that matches their figure in size.
4. **A very volatile market.** 2025 had about 575 hours of negative prices and 2026 so far 465; since October
   2025 prices change every quarter-hour. We do not know which years e2m's average covers; in calmer years the
   spreads were smaller. This is why 2026 (2.15 ct) is higher than 2025 (1.80 ct).
5. **Working against us:** the heat store holds only about 1.9 hours of engine heat (2.3 MWh), and each day is
   planned on its own (no shifting across midnight), which limits the result.

Summary for a CHP operator: in real operation with price forecasts, expect clearly less than the ~2 ct per kWh
shown here. The part that comes from not running in cheap hours (the boiler takes over) does not depend on
forecasts as much, because negative and very low prices are predictable from the wind and solar forecast.

The CHP + e-boiler site (1.90 ct per kWh) is not comparable with e2m: most of its value comes from using
power on site and from the e-boiler, not from selling power at better times.

## Caveats

- **Perfect knowledge of the published day prices.** For consumers on a spot tariff this is reachable: the
  prices are published at about 12:45 the day before and the plan can follow them. For CHP sites, whose power is
  sold in that auction, the result is an upper bound (see above). The CHP reports state this in their notes.
- **Sample sites, not real customers.** All five sites are reference plants defined in `core/samples.py` (sizes,
  tariffs, gas price 45 €/MWh Hs, nEHS CO₂ price, KWKG surcharge 8 ct/kWh incl. bonuses, a factory buying at
  spot + 60 €/MWh). A real site's result depends on its own load, buffers, contract and grid fees.
- **The CHP runs above use one gas price (45 €/MWh Hs) for all 23 months.** That fits 2025; from about
  August 2026 power and gas prices roughly doubled (day-ahead 100 → 237 €/MWh in November), so the CHP figures
  overstate late 2026. Since 1 Dec 2026 the samples use 103 €/MWh (TTF 88 + 15) and the KWKG § 7(1) band rate
  of 4.75 ct/kWh. With those values a 400 kW hospital CHP gained 0.27 ct/kWh in November 2026
  ([field_test_2026-12-01.md](field_test_2026-12-01.md)). The stored runs were not recomputed.
- **"Usual operation" is a simple rule** (fixed hours, thermostat, heat-led CHP). A site that already reacts to
  prices will save less.
- Each day is planned on its own (00:00 to 24:00) and must end at least as full as the usual operation that day.
  How long a unit has already run or stood still is not carried over midnight.
- KWKG hours and the annual peak start at zero on 1 January 2025 and on 1 January 2026.
- Temperature for the last days of the period comes from the Open-Meteo forecast where the archive did not yet
  cover them.
- Run time per site: cold store 49 s, EV depot 63 s, cement plant 116 s, CHP 1 MW about 7 min, CHP + e-boiler
  about 20 min (median solve 0.9 s per day, up to 6.6 s). The CHP + e-boiler site is above the 15-minute target.

Per-site details (monthly tables, cost types, notes): `reports/backtest_<site>.md`; full daily data:
`reports/backtests/<site>_2025-01-01_2026-11-27.json`.
