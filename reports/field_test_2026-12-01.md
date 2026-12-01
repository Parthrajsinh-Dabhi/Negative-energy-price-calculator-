# Field test with public real data, 1 December 2026

Two personas use the tool with real public data on real day-ahead prices:

- an energy manager at a small metalworking company with 8 electric vans;
- a CHP operator at a hospital with a 400 kW gas engine.

Every number the app shows was checked against an independent calculation that shares no code with the engine.

Reproduce with `python reports/field_test/run_field_test.py` while the app runs on port 8000. Raw results are in [field_test/results_2026-12-01.json](field_test/results_2026-12-01.json).

## Data used

| What | Source |
|---|---|
| Real 15-minute load of a German company (KIT "LG 30": 527 MWh/a, peak 168.5 kW) | KIT, Zenodo record 3899018, CC BY 4.0 (measured 2017, moved to 2026 with weekdays aligned) |
| Day-ahead prices, 1 Jan to 3 Dec 2026 | Energy-Charts / SMARD (the app's own data layer) |
| Temperatures | Open-Meteo |
| CHP data sheet: MWM TCG 3016 V08, 400 kW el, 43.1 % el / 43.6 % th | MWM product brochure |
| KWK surcharge: KWKG 2025 § 7(1) bands 8 / 6 / 5 / 4.4 / 3.4 ct/kWh; a 400 kW plant feeding in gets 5.275 ct/kWh | gesetze-im-internet.de, read 1 Dec 2026 |
| Gas bill price: TTF 88 €/MWh (18 Nov 2026) + 15 €/MWh grid fee and taxes = 103 €/MWh (Hs) | app reference value |

### Not real

- **Grid fees:** the 2026 price sheets of Netz Leipzig and Bayernwerk could not be read automatically (compressed PDFs). The energy-manager tariff therefore uses typical 2026 values:
  - Arbeitspreis 35 €/MWh;
  - Leistungspreis 110 €/kW and year;
  - levies 21 €/MWh.
- **Assumed plant details:** the e-van fleet (8 × 11 kW, about 36 kWh per van per day, plugged in 17:00 to 06:30) and the hospital heat demand (300 kW base, 1,300 kW on the coldest day, 40 m³ store).

## Results

### Is the arithmetic right?

| Check | Result |
|---|---|
| Energy manager, tomorrow (2 Dec), real prices: app plan vs. an independent LP (scipy/HiGHS) of the same day | **identical: 93.78 € vs 93.78 €**, same 308 kWh charged |
| Energy manager, most negative day of 2026 (5 Apr, 69 negative quarter-hours, down to −114.5 €/MWh) | **identical: 17.64 € vs 17.64 €**; 164 of 308 kWh charged at negative prices |
| CHP, tomorrow: every euro component recomputed from the schedule with the plain formulas | **difference 0.00 €** for power revenue, KWK surcharge, gas CHP, gas boiler, CO₂, starts |
| CHP, tomorrow: each quarter-hour's on/off compared with the hand-computed margin "is running worth more than making the heat in the boiler" | **96 of 96 agree** (break-even 158.5 €/MWh; prices 169 to 324 €/MWh, so it runs all day) |
| CHP on 5 Apr | **0 h** CHP at negative prices; **0 kWh** KWK surcharge counted at prices ≤ 0 (KWKG § 7(5)); heat covered in every quarter-hour |
| All 5 sample sites on tomorrow's real prices | all `optimal`, 0 violations, solved in 0.1 to 0.4 s |

The engine computes the right plan and the right euros for the inputs it is given. The independent checker reported no violation in any test.

### What it is worth to these two sites

| Site | Period | Plan vs. usual |
|---|---|---|
| Metalworking company, 8 e-vans, real load | 90 days, Sep to Nov 2026 | **3,825 € saved**: 1,632 € energy + 2,193 € lower annual peak. Never worse on any day. Vans paid 188 instead of 247 €/MWh, 7.1 ct per shifted kWh. About 15,000 € a year. |
| Same site, tomorrow | 2 Dec | 20 € (prices are flat at night this week) |
| Hospital CHP 400 kW, gas 103 €/MWh, KWK hours already used up | November 2026 | **710 €** (0.27 ct per kWh of CHP power). The plan stops the engine for 62 of 720 hours when power is cheap. |
| Hospital CHP, tomorrow | 2 Dec | 0 €: "Keep the usual schedule". At 169 to 324 €/MWh the engine should run all day, and it does. |

The CHP result is the honest one. In winter, with power above about 160 €/MWh, a heat-led CHP already runs almost all the time, so there is little to optimise. The money for CHP comes in spring and summer with low and negative prices.

The large CHP numbers in the sample backtest (176 k€, 1.97 ct/kWh over 2025 to 2026) were computed with a gas price of 45 €/MWh and an 8 ct surcharge. That gas price fits 2025, but not late 2026. The samples now use 103 €/MWh and the § 7 band rate, 4.75 ct for 1 MW. The stored 23-month backtests still carry the old values and are labelled as such below.

## Fixed during this test

1. **Block cost on the "Laufzeiten" card:** for energy managers it showed the whole site's bill during the block (25,601 € for a 32.5 MWh mill block). It now shows the asset's own cost (6,172 €, about 190 €/MWh all-in).
2. **KWK default in the CHP wizard:** it gave the first 50 kW 16 ct (§ 7(3a) applies only to plants up to 50 kW). Now 8 ct per § 7(1): a 1 MW plant gets 4.75 instead of 5.15 ct/kWh.
3. **CHP samples:** gas 45 → 103 €/MWh (TTF + 15), surcharge 8 → 4.75 ct/kWh. Tests that check engine mechanics keep the old scenario explicitly.
4. **Backtests starting mid-year:** they assumed 0 KWK hours used on the start day. They now start with the hours a heat-led year would have used since 1 January (capped). The CHP November result changed from 30 € to 710 €.
5. **Real meter files** ("29.10.2017 02:15:00 a / b" at the October clock change) lost 8 values. The a/b markers are now read correctly.
6. **A file with 30 meter columns** silently used the first column. It now says so in German ("Die Datei hat 30 Wertespalten …"), and upload warnings are shown in the app (they were not shown at all before).
7. **Vertrauen page:** "1,693.2 %" saving share for the CHP replaced by "1,97 ct je kWh BHKW-Strom". Weather no longer shows "fehlt" (missing) for energy managers, who don't need it.
8. **Language and look:**
   - The German UI showed raw keys (`public_holidays`, `gas_price_hi`, `nehs_price`), English sources, English units (`degC (mean)`) and English engine messages. All are German now.
   - All em and en dashes and "·" separators are gone from the app, the API sentences and the e-mail alert. Ranges read "02:00 bis 06:00" / "from 02:00 to 06:00".
   - Sample sites have German names.
   - The forecast band no longer claims "8 von 10 Fällen"; it says about 7 of 10, which is what was measured.
   - The grid-import axis ends at a round number.
9. **Setup wizard:** a CHP step showed 7 "Weiß ich nicht, typischen Wert … nehmen" links, although an empty field already uses the typical value. The link now appears only after the user typed something else. The intro says that empty fields use the typical value.

Tests: 609 Python and 40 web tests pass. The build is current.

## Usability: would they use it straight away?

**Energy manager.**
- Step 1 needs 4 entries: name, state, night base load, day base load.
- A plan shows within a second.
- The answer card works as a 5-second read: what to run, when, how much it saves, plus green check chips.

Friction left:
- The daily plan uses two base-load numbers. An uploaded Lastgang improves only the back-calculation, not tomorrow's plan.
- E-van plans come in several short windows ("03:30 bis 04:00, 18:15 bis 18:30, … und 1 weitere"). That is optimal, but it suits a load-management system better than a person.
- There is no interface to a load manager or building controls. Someone has to act on the plan every day.

**CHP operator.**
- Step 1 needs 2 entries.
- The answer is right and honest: "keep the usual schedule" when nothing is to be gained.
- The marketer deadline (09:30) is visible.

Friction left:
- Direct marketers want the schedule in their own format or portal; the app exports a plain CSV.
- In winter the tool will mostly say "run as usual", so its value shows in spring and summer.

**Look.** It is clean and consistent, German throughout and readable on a phone. It no longer reads as generated.

## Scores (my judgement, not user-tested)

| | Before this test | Now |
|---|---|---|
| Correct arithmetic for the given inputs | not independently checked | **9/10**: exact against an independent LP and hand calculation |
| Realistic defaults (gas, KWK, tariffs) | 6/10 | **8/10** |
| Usability for a first visit | 6.5/10 | **7.5/10** |
| Professional look, no generated feel | 6/10 | **8/10** |
| Ready for a real customer to use daily | 4/10 | **5/10**: needs a real-user test and an interface to the plant or the marketer |

Getting usability to 8 to 9 needs things only a real user can provide:

1. Run [docs/USABILITY_TEST.md](../docs/USABILITY_TEST.md) with 2 energy managers and 2 CHP operators.
2. Use the uploaded Lastgang as the base load for tomorrow's plan too.
3. Export in the format the user's direct marketer asks for.

## Limits of this test

- The KIT load is real but from 2017, moved to 2026. The vans, the hospital heat demand and the grid fees are assumptions.
- No real person used the app. The usability findings come from walking every screen and both wizards with a browser script, not from user sessions.
- The gas price is one value (103 €/MWh). There is no free gas price history, so backtests cannot follow gas over time. That matters most for CHP.
