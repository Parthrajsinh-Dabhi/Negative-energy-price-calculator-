import { describe, expect, it } from "vitest";
import { userSetKeys } from "../lib/setup/userSet";
import type { SavedSetup } from "../state/setup";

const base = { sampleId: null, city: "Nürnberg" as const, savedAt: "2026-12-01T10:00:00Z" };

describe("userSetKeys", () => {
  it("a sample or imported site without a form has no typed values", () => {
    const s = { ...base, role: "consumer", site: {}, form: null } as unknown as SavedSetup;
    expect(userSetKeys(s)).toEqual([]);
  });

  it("typed fields count, empty ones and 'typical value' clicks do not", () => {
    const s = {
      ...base,
      role: "chp",
      deadline: "09:30",
      site: {},
      form: { gasPrice: 103, co2Price: null, surchargeCt: 5.275, hoursUsed: 2200, marketerFee: 3, typicalUsed: ["marketerFee"] },
    } as unknown as SavedSetup;
    expect(userSetKeys(s)).toEqual(["public_holidays", "gas_price", "kwkg_surcharge", "kwkg_hours_used_ytd"]);
  });
});
