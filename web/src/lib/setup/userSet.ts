/**
 * Which plan assumptions the user typed in themselves (sent as PlanRequest.user_set), so the plan shows
 * "Ihre Eingabe" for them and "typischer Wert" only for what was left empty or taken as typical.
 * A setup without a form (sample site, imported engine JSON) has no typed values.
 */
import type { SavedSetup } from "../../state/setup";

const CONSUMER: Record<string, string> = {
  spotSharePct: "spot_share",
  fixedPrice: "fixed_price",
  gridFee: "grid_energy_charge",
  levies: "levies",
  capacityCharge: "capacity_charge",
  currentPeakKw: "current_annual_peak",
};

const CHP: Record<string, string> = {
  gasPrice: "gas_price",
  co2Price: "co2_price",
  surchargeCt: "kwkg_surcharge",
  hoursUsed: "kwkg_hours_used_ytd",
  marketerFee: "marketing_fee",
  purchaseAdder: "purchase_adder",
  purchasePrice: "purchase_price",
  eboilerExtra: "eboiler_extra_charges",
};

export function userSetKeys(setup: SavedSetup): string[] {
  const form = setup.form as (Record<string, unknown> & { typicalUsed?: string[] }) | null;
  if (!form) return [];
  const typicalUsed = new Set(form.typicalUsed ?? []);
  const map = setup.role === "consumer" ? CONSUMER : CHP;
  const keys = Object.entries(map)
    .filter(([field]) => form[field] !== null && form[field] !== undefined && !typicalUsed.has(field))
    .map(([, key]) => key);
  return ["public_holidays", ...keys];
}
