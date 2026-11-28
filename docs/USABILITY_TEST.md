# Usability test: 5-second test and setup task

Goal (from `docs/APP_SPEC.md`): an energy manager or CHP operator who opens "Morgen" sees **what to run, what it is
worth compared with their usual operation, and why**, without reading a caption. They can also set up their own
site in **under 5 minutes** without help.

## Participants

- **5 real users**, not colleagues from this project: at least 2 energy managers (industry or commerce, with a
  spot share or a Leistungspreis) and at least 2 CHP operators or their technicians. The fifth can have either role.
- Record for each participant: role, company type, years in the job, whether they already plan by price
  (yes/no/partly), and the tool they use today (Excel, marketer portal, none).
- 30 minutes each, in person or by screen sharing. Thank participants with a small gift or a copy of the results.

## Setup per session

- Laptop with the app running (`uvicorn api.main:app --port 8000`) and a fixed clock
  (`NEG_PRICE_NOW=2026-11-28T13:00`), so every participant sees the same day. As a fallback without network, use
  `?mock=1` (fixture data).
- Use a fresh browser profile or private window (no saved setup), German language, and 1280 px width. Also run
  one session on a phone (400 px) if possible.
- Prepare a printed **site card** per role with the data a participant would have to hand:
  - Energy manager: "Kühlhaus in Niedersachsen (Stadt Hamburg); 4 Verdichter, zusammen 400 kW; Temperatur
    zwischen −24 und −20 °C; heute nach Thermostat; Grundlast 150 kW (tagsüber 220 kW); 100 % Spot;
    Netzentgelt 28 €/MWh; Leistungspreis 105 €/kW und Jahr; bisherige Jahresspitze 650 kW." Leave some values
    out on purpose (for example the levies), so the participant has to use "Weiß ich nicht".
  - CHP operator: "BHKW in Bayern (Stadt Nürnberg), 1.000 kW el, Mindestlast 500 kW, elektrischer Wirkungsgrad
    40 %, thermischer 48 %; Wärmespeicher 50 m³ (90/50 °C); Spitzenkessel 2.500 kW; Wärmebedarf 300 kW
    Grundlast, 2.400 kW am kältesten Tag; Gas laut Rechnung 45 €/MWh (Hs); KWK-Zuschlag 8 ct/kWh, 3.000 h in
    diesem Jahr genutzt; Strom wird über einen Vermarkter eingespeist."
    (These values are those of the samples in `core/samples.py`, so the result can be compared with the sample.)
- Roles: one moderator (reads the script, does not help) and one note-taker (fills in the sheet below). Record
  the screen and audio if the participant agrees, and get written consent.

## Task 1: the 5-second test ("Morgen" screen)

1. Moderator: "Ich zeige Ihnen gleich fünf Sekunden lang eine Seite. Danach stelle ich drei Fragen." Show the
   Morgen screen of the sample for the participant's role (Kühlhaus or Zementmühle / BHKW 1 MW), already loaded
   and scrolled to the top. Hide it after **5 seconds**.
2. Ask, and write down the answers word for word:
   1. "Was soll morgen laufen, und wann?"
   2. "Was bringt das, und im Vergleich wozu?"
   3. "Warum gerade dann?" (expected: cheap hours, a low or negative price; for a CHP: expensive hours / boiler
      instead)
3. Then ask: "Gab es ein Wort, das Sie nicht verstanden haben?" Note every word they name.

**Pass for one participant:** questions 1 and 2 are correct (asset + approximate time; amount + "gegenüber
üblich/wärmegeführt"). Question 3 is a bonus.

## Task 2: set up your own site

1. Moderator: "Richten Sie bitte die Anlage auf dieser Karte ein, bis Sie den Plan für morgen sehen. Denken Sie
   laut. Ich helfe nicht." Hand over the site card. Start the timer when they click the role card on the start
   page.
2. Stop the timer when the Morgen screen shows a plan for their own site.
3. Do not help. If the participant is stuck for 60 s, note "stuck" and the step, then give the smallest hint
   possible and note that too.

**Pass for one participant:** plan reached in **under 5 minutes**, with at most one hint.

## Task 3: three short questions (2 minutes)

- "Würden Sie dem Betrag trauen? Was müssten Sie sehen, um ihm zu trauen?" (Watch whether they expand a money row
  or open "Vertrauen" by themselves.)
- "Was würden Sie mit dem Plan als Nächstes tun?" (Expected: CSV export, give it to the control room or marketer.)
- "Würden Sie die 13-Uhr-E-Mail nutzen?" (Show an example from `reports/alerts/`.)

## Note-taker sheet (one per participant)

| field | value |
|---|---|
| participant id, role, date | |
| 5 s: Q1 answer (verbatim) / correct? | |
| 5 s: Q2 answer (verbatim) / correct? | |
| 5 s: Q3 answer (verbatim) / correct? | |
| words not understood | |
| setup: time (mm:ss) | |
| setup: steps where stuck (step, seconds, hint given) | |
| setup: fields answered with "Weiß ich nicht" | |
| setup: errors or wrong values entered (and whether the plausibility note caught them) | |
| setup: plan reached? (yes / no) | |
| trust: expanded a money row / opened Vertrauen without prompting? | |
| next step they would take | |
| would use the 13:00 e-mail? | |
| quotes worth keeping | |
| severity of each problem (1 = cosmetic, 2 = slows down, 3 = blocks or misleads) | |

## Pass criteria for the round (all 5 participants)

1. **5-second answer:** at least 4 of 5 answer Q1 and Q2 correctly.
2. **Setup under 5 minutes:** at least 4 of 5 reach their plan in under 5:00 with at most one hint; nobody takes
   longer than 8:00.
3. **No jargon:** no word on the Start, Setup or Morgen screens is named as not understood by 2 or more participants.
   Terms on the Vertrauen screen do not count.
4. **No misleading numbers:** no participant reads the saving as something else (for example as the total bill or
   a monthly figure). Any such case is a severity 3 problem and must be fixed before the next round.

If a criterion fails, fix the top severity 3 and 2 problems and run the round again with 5 new participants.

## Report

Write the results into `reports/usability_<date>.md`: participants (anonymised), the pass/fail table per
criterion, setup times (median and maximum), the list of problems by severity with the screen and a quote, and the
changes decided.
