/**
 * Screens in demo mode (fixtures): Tomorrow's answer card (5-second test), Savings, Trust, routing and the
 * setup wizard from template to saved site.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import type { PlanResponse } from "../api/types";
import { AnswerCard } from "../components/AnswerCard";
import planConsumer from "../fixtures/plan_consumer.json";
import planChp from "../fixtures/plan_chp.json";
import { MoneyTable } from "../components/MoneyTable";
import { Savings } from "../pages/Savings";
import { Setup } from "../pages/Setup";
import { Trust } from "../pages/Trust";
import { renderApp, setMock } from "./render";

vi.mock("../components/charts/EChart", () => ({
  EChart: ({ label }: { label: string }) => <div role="img" aria-label={label} />,
}));

beforeEach(() => setMock(true));
afterEach(() => setMock(null as unknown as boolean));

describe("Tomorrow answer card", () => {
  it("energy manager: action + time window, € vs usual, guarantees, data line", () => {
    renderApp(<AnswerCard plan={planConsumer as unknown as PlanResponse} site={null} deadline={null} onExport={() => {}} />);
    const h = screen.getByRole("heading", { level: 1 });
    expect(h.textContent).toMatch(/^Morgen: /);
    expect(h.textContent).toMatch(/\d{2}:\d{2}/);
    // German asset name (name_de) and "von … bis …"
    expect(h.textContent).toMatch(/Rohmühle 1 von \d{2}:\d{2} bis \d{2}:\d{2}/);
    expect(screen.getByTestId("answer-amount").textContent).toMatch(/€/);
    expect(screen.getByText(/gegenüber Ihrem üblichen Fahrplan|üblicher Fahrplan/)).toBeInTheDocument();
    const chips = within(screen.getByRole("list", { name: "Das hält der Plan ein" }));
    expect(chips.getByText("Keine neue Lastspitze")).toBeInTheDocument();
    expect(screen.getByText(/Börsenpreise Stand/)).toBeInTheDocument();
  });

  it("CHP: schedule + € vs heat-led, deadline, gas from the contract in the data line", () => {
    renderApp(<AnswerCard plan={planChp as unknown as PlanResponse} site={null} deadline="09:30" onExport={() => {}} />);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toMatch(/^Morgen: BHKW .*\d{2}:\d{2}.* laufen lassen\.$/);
    expect(screen.getByText(/besser als der übliche wärmegeführte Betrieb/)).toBeInTheDocument();
    // the KWKG-hours value inside the saving is explained in one plain sentence
    expect(screen.getByTestId("answer-note").textContent).toMatch(/KWKG-Zuschlag/);
    expect(screen.getByText("Abgabe beim Vermarkter")).toBeInTheDocument();
    expect(screen.getByText(/Gas .*€\/MWh/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Fahrplan als CSV/ })).toBeInTheDocument();
  });

  it("English toggle", () => {
    renderApp(<AnswerCard plan={planConsumer as unknown as PlanResponse} site={null} deadline={null} onExport={() => {}} />, { lang: "en" });
    expect(screen.getByRole("heading", { level: 1 }).textContent).toMatch(/^Tomorrow: run Raw mill 1 from \d{2}:\d{2} to \d{2}:\d{2}/);
  });

  it("keeps the usual schedule when no plan is better", () => {
    const base = planChp as unknown as PlanResponse;
    const kept: PlanResponse = { ...base, answer: { ...base.answer, kept_usual: true, saving_eur: 0, saving_range_eur: null, saving_note_de: "", saving_note_en: "" } };
    renderApp(<AnswerCard plan={kept} site={null} deadline={null} onExport={() => {}} />);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Üblichen Fahrplan beibehalten. Morgen gibt es keine bessere Option.");
    expect(screen.getByText(/wärmegeführte Betrieb ist schon richtig/)).toBeInTheDocument();
  });

  it("money table names the KWKG-hours value in plain words", () => {
    renderApp(<MoneyTable plan={planChp as unknown as PlanResponse} site={null} />);
    expect(screen.getByText("Wert der knappen KWK-Förderstunden (kein Geldfluss)")).toBeInTheDocument();
  });
});

describe("Savings (Rückrechnung)", () => {
  it("shows a sample's back-calculation: total, worst month, days worse, monthly bars", async () => {
    renderApp(<Savings role="consumer" />);
    expect(screen.getAllByText("Rückrechnung").length).toBeGreaterThan(0);
    expect(await screen.findByText("Ersparnis im Zeitraum")).toBeInTheDocument();
    expect(screen.getByText("Schwächster Monat")).toBeInTheDocument();
    expect(screen.getByText("Tage teurer als üblich")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Ersparnis je Monat" })).toBeInTheDocument();
    expect(screen.getAllByText(/gegenüber Ihrem üblichen Fahrplan/).length).toBeGreaterThan(0);
    // monthly table: 12 months
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("row").length).toBe(13);
    // energy manager: own CSV upload needs an own site first
    expect(screen.getByText("Mit eigenem Lastgang rechnen")).toBeInTheDocument();
    expect(screen.getByText(/Einen eigenen Lastgang können Sie/)).toBeInTheDocument();
  });

  it("own site: starts POST /api/backtest, polls and shows the result; CSV upload is offered", async () => {
    const saved = {
      role: "consumer",
      site: (await import("../fixtures/samples.json")).default.cement_mill.site,
      form: null,
      sampleId: null,
      city: "Stuttgart",
      savedAt: "2026-11-27T10:00:00.000Z",
    };
    window.localStorage.setItem("npe.setup.consumer", JSON.stringify({ ...saved, site: { ...saved.site, name: "Mein Werk" } }));
    renderApp(<Savings role="consumer" />);
    expect(screen.getByRole("radio", { name: "Ihre Anlage: Mein Werk" })).toHaveAttribute("aria-checked", "true");
    fireEvent.click(screen.getByRole("button", { name: "Rückrechnung starten" }));
    expect(await screen.findByText("Ersparnis im Zeitraum", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "CSV-Datei wählen" })).toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem("npe.backtest.consumer") ?? "{}").savedAt).toBe(saved.savedAt);
  });

  it("CHP: compared with heat-led operation", async () => {
    renderApp(<Savings role="chp" />);
    expect(await screen.findByText("Ersparnis im Zeitraum")).toBeInTheDocument();
    expect(screen.getAllByText(/gegenüber wärmegeführt/).length).toBeGreaterThan(0);
    expect(screen.queryByText("Mit eigenem Lastgang rechnen")).toBeNull();
  });
});

describe("Trust", () => {
  it("shows freshness, forecast record, back-calculations, method, dated assumptions and licences", async () => {
    renderApp(<Trust role="chp" />);
    expect(await screen.findByText("Wie aktuell sind die Daten?")).toBeInTheDocument();
    expect(screen.getByText("Börsenpreise")).toBeInTheDocument();
    expect(screen.getByText("veraltet")).toBeInTheDocument();
    expect(screen.getByText(/lag der echte Preis in der angegebenen Spanne/)).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Prognose und echter Preis/ })).toBeInTheDocument();
    expect(screen.getByText("Bilanz der Rückrechnungen (Beispielanlagen)")).toBeInTheDocument();
    expect(screen.getByText("BHKW 1 MW")).toBeInTheDocument();
    expect(screen.getByText("So rechnet der Plan")).toBeInTheDocument();
    expect(screen.getByText(/Die Wärme ist in jeder Viertelstunde gedeckt/)).toBeInTheDocument();
    expect(await screen.findByText("Gas Großhandel (TTF)")).toBeInTheDocument();
    expect(screen.getByText("KWK-Förderstunden 2026")).toBeInTheDocument();
    expect(screen.getByText(/Energy-Charts \(Fraunhofer ISE\), Datenquelle Bundesnetzagentur \| SMARD\.de, Lizenz CC BY 4\.0/)).toBeInTheDocument();
    expect(screen.getByText(/Open-Meteo\.com, Lizenz CC BY 4\.0/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "CC BY 4.0" })).toHaveAttribute("href", "https://creativecommons.org/licenses/by/4.0/");
  });
});

describe("routing and navigation", () => {
  it("Start: two role cards and example chips; role screens have their own navigation", async () => {
    renderApp(<App />);
    expect(screen.getByText("Ich verbrauche Strom")).toBeInTheDocument();
    expect(screen.getByText("Ich betreibe ein BHKW")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Zementmühle" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "BHKW + E-Kessel" })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Hauptnavigation" })).toBeNull();
  });

  it("CHP navigation leads to every CHP screen, not the energy-manager ones", async () => {
    renderApp(<App />, { route: "/bhkw/vertrauen" });
    const nav = screen.getByRole("navigation", { name: "Hauptnavigation" });
    const links = within(nav).getAllByRole("link").map((a) => a.getAttribute("href"));
    expect(links).toEqual(["/bhkw/morgen", "/bhkw/woche", "/bhkw/ersparnis", "/bhkw/vertrauen", "/bhkw/einrichtung"]);
    expect(await screen.findByText("So rechnet der Plan")).toBeInTheDocument();
  });

  it("language toggle switches the whole app", async () => {
    renderApp(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Sprache auf Englisch umstellen" }));
    expect(await screen.findByText("I run a CHP plant")).toBeInTheDocument();
  });

  it("Week: seven day tiles, the band chart and what it means", async () => {
    renderApp(<App />, { route: "/energie/woche" });
    expect(await screen.findByText("Die nächsten 7 Tage")).toBeInTheDocument();
    expect(await screen.findByText("Was das für Sie heißt")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Preisprognose mit Spanne" })).toBeInTheDocument();
  });

  it("unknown paths show a plain message with the way back", () => {
    renderApp(<App />, { route: "/energie/foo" });
    expect(screen.getByText("Diese Seite gibt es nicht.")).toBeInTheDocument();
  });

  it("a sample chip on Start opens Tomorrow with the plan", async () => {
    renderApp(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Zementmühle" }));
    expect(await screen.findByRole("heading", { level: 1, name: /^Morgen: / }, { timeout: 4000 })).toBeInTheDocument();
  });
});

describe("Setup wizard", () => {
  it("energy manager: template -> 4 steps -> saved site JSON in localStorage", async () => {
    renderApp(<Setup role="consumer" />);
    fireEvent.click(await screen.findByRole("button", { name: "Kühlhaus" }));
    expect(screen.getByText(/Vorlage „Kühlhaus“ übernommen/)).toBeInTheDocument();
    expect(screen.getByText("Schritt 1 von 4")).toBeInTheDocument();
    for (const n of [2, 3, 4]) {
      fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
      expect(screen.getByText(`Schritt ${n} von 4`)).toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole("button", { name: "Speichern und Plan ansehen" }));
    const saved = JSON.parse(window.localStorage.getItem("npe.setup.consumer") ?? "null");
    expect(saved.role).toBe("consumer");
    expect(saved.sampleId).toBe("cold_store");
    expect(saved.site.role).toBe("consumer");
    expect(Array.isArray(saved.site.assets)).toBe(true);
    expect(saved.site.tariff).toHaveProperty("capacity_charge_eur_kw_year");
  });

  it("energy manager: missing fields block the step, 'I don't know' fills typical values", async () => {
    renderApp(<Setup role="consumer" />);
    await screen.findByRole("button", { name: "Kühlhaus" });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    expect(screen.getByText("Schritt 1 von 4")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(/fehlt noch etwas/);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Werk Süd" } });
    fireEvent.change(screen.getByLabelText("Grundlast nachts und am Wochenende"), { target: { value: "1.200" } });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    expect(screen.getByText("Schritt 2 von 4")).toBeInTheDocument();
    // empty fields use the typical value; the reset link appears only after typing something else
    expect(screen.queryByRole("button", { name: /Typischen Wert 25 €\/MWh nehmen/ })).toBeNull();
    fireEvent.change(screen.getByLabelText("Netzentgelt (Arbeitspreis)"), { target: { value: "31" } });
    fireEvent.click(screen.getByRole("button", { name: /Typischen Wert 25 €\/MWh nehmen/ }));
    expect(screen.getByLabelText("Netzentgelt (Arbeitspreis)")).toHaveValue("25");
    expect(screen.getAllByText("typischer Wert").length).toBeGreaterThan(0);
  });

  it("CHP: gas price is asked from the bill (Hs) with a note, CO2 scheme + KWKG hours", async () => {
    renderApp(<Setup role="chp" />);
    fireEvent.click(await screen.findByRole("button", { name: "BHKW 1 MW" }));
    fireEvent.click(within(screen.getByRole("navigation", { name: "Schritte der Einrichtung" })).getByRole("button", { name: /Geld/ }));
    expect(screen.getByLabelText("Gaspreis laut Rechnung")).toBeInTheDocument();
    expect(screen.getByText(/Gasrechnungen beziehen sich auf den Brennwert \(Hs\)/)).toBeInTheDocument();
    expect(screen.getByText("national (BEHG)")).toBeInTheDocument();
    expect(screen.getByLabelText("Förderstunden in diesem Jahr schon genutzt")).toBeInTheDocument();
    expect(screen.getByText(/Jahresgrenze 2026: 3.300 geförderte Vollbenutzungsstunden/)).toBeInTheDocument();
    // live plausibility: a tiny boiler cannot cover the coldest day
    fireEvent.click(within(screen.getByRole("navigation", { name: "Schritte der Einrichtung" })).getByRole("button", { name: /Wärme/ }));
    fireEvent.change(screen.getByLabelText("Spitzenkessel"), { target: { value: "10" } });
    // shown at the field and in the plausibility panel
    await waitFor(() => expect(screen.getAllByText(/BHKW und Kessel zusammen schaffen/).length).toBe(2));
    fireEvent.click(within(screen.getByRole("navigation", { name: "Schritte der Einrichtung" })).getByRole("button", { name: /E-Kessel/ }));
    fireEvent.click(screen.getByRole("button", { name: "Speichern und Plan ansehen" }));
    const saved = JSON.parse(window.localStorage.getItem("npe.setup.chp") ?? "null");
    expect(saved.site.boiler.q_max_kw_th).toBe(10);
    expect(saved.site.fuel.gas_price_basis).toBe("hs");
    expect(saved.deadline).toBe("09:30");
    expect(saved.sampleId).toBeNull();
  });
});
