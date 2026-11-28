/**
 * Demo ("mock") mode: the app serves the fixtures in src/fixtures instead of calling the API.
 * On with VITE_MOCK=1 (`npm run dev:mock`) or `?mock=1` in the URL (remembered for the tab;
 * `?mock=0` switches it off again).
 */
const KEY = "npe.mock";

function readFlag(): boolean {
  if (import.meta.env.VITE_MOCK === "1") return true;
  if (typeof window === "undefined") return false;
  const param = new URLSearchParams(window.location.search).get("mock");
  try {
    if (param === "1") window.sessionStorage.setItem(KEY, "1");
    if (param === "0") window.sessionStorage.removeItem(KEY);
    return window.sessionStorage.getItem(KEY) === "1";
  } catch {
    return param === "1";
  }
}

let cached: boolean | null = null;

export function isMockMode(): boolean {
  if (cached === null) cached = readFlag();
  return cached;
}

/** Tests only: forget the cached flag so the next call re-reads env/URL. */
export function resetMockModeForTests(value: boolean | null = null): void {
  cached = value;
}

/** The sample site whose real engine output the demo plan fixtures contain, per role. */
export const MOCK_PLAN_SAMPLE = { consumer: "cement_mill", chp: "chp_1mw" } as const;
