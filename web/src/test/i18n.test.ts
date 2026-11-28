import { describe, expect, it } from "vitest";
import { de } from "../i18n/de";
import { en } from "../i18n/en";
import { parseNumber, inputText } from "../components/setup/fields";
import { fmtEur, fmtNumber, fmtPrice, fmtTime, formatters } from "../lib/format";

/** Same keys (recursively) in both dictionaries; arrays of the same length. */
function shape(x: unknown, path = ""): string[] {
  if (Array.isArray(x)) return [`${path}[${x.length}]`];
  if (typeof x === "function") return [`${path}()`];
  if (x && typeof x === "object") return Object.keys(x).sort().flatMap((k) => shape((x as Record<string, unknown>)[k], `${path}.${k}`));
  return [path];
}

describe("i18n", () => {
  it("German and English have the same keys", () => {
    expect(shape(en)).toEqual(shape(de));
  });

  it("German number and money format", () => {
    expect(fmtNumber(1234.5, "de", 1)).toBe("1.234,5");
    expect(fmtEur(1234.56, "de", { digits: 2 }).replace(/\s/g, " ")).toBe("1.234,56 €");
    expect(fmtPrice(-12.3, "de", 1)).toBe("-12,3 €/MWh");
    expect(fmtTime("2026-11-28T13:45:00+01:00", "de")).toBe("13:45");
    expect(formatters("en").num(1234.5, 1)).toBe("1,234.5");
  });

  it("parses typed numbers in the user's format", () => {
    expect(parseNumber("1.234,5", "de")).toBe(1234.5);
    expect(parseNumber("1,5", "de")).toBe(1.5);
    expect(parseNumber("1.5", "de")).toBe(1.5);
    expect(parseNumber("2.000", "de")).toBe(2000);
    expect(parseNumber("", "de")).toBeNull();
    expect(Number.isNaN(parseNumber("abc", "de"))).toBe(true);
    expect(parseNumber("1,234.5", "en")).toBe(1234.5);
    expect(inputText(0.25, "de")).toBe("0,25");
    expect(inputText(null, "de")).toBe("");
  });

  it("licence notes name both sources and CC BY 4.0", () => {
    for (const t of [de, en]) {
      const text = t.trust.licences.join(" ");
      expect(text).toContain("Energy-Charts");
      expect(text).toContain("Bundesnetzagentur | SMARD.de");
      expect(text).toContain("Open-Meteo");
      expect(text.match(/CC BY 4\.0/g)?.length).toBeGreaterThanOrEqual(2);
    }
  });
});
