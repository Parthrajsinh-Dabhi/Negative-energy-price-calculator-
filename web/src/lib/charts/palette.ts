/**
 * Chart colours. One accent (teal) for the plan, slate for "usual", red for negative prices and limits,
 * green tint for cheap hours. Text uses the slate inks, never a series colour.
 */
export const C = {
  plan: "#0f766e",
  planSoft: "rgba(15,118,110,0.14)",
  usual: "#64748b",
  price: "#9aa5b1",
  cheap: "#1f8f55",
  negative: "#dc2626",
  limit: "#dc2626",
  band: "rgba(100,116,139,0.18)",
  grid: "#e2e5e9",
  axis: "#64748b",
  text: "#334155",
  muted: "#64748b",
  secondary: "#b45309",
  wash: "rgba(15,118,110,0.06)",
} as const;

/** Hatching for forecast bars (secondary encoding next to the lighter colour). */
export const FORECAST_DECAL = {
  symbol: "rect",
  symbolSize: 1,
  dashArrayX: [1, 0],
  dashArrayY: [2, 3],
  rotation: Math.PI / 4,
  color: "rgba(255,255,255,0.75)",
} as const;

export const AXIS_LABEL = { color: C.axis, fontSize: 11 } as const;
