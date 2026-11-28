/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: { DEFAULT: "#0f172a", soft: "#334155", muted: "#64748b", faint: "#94a3b8" },
        paper: { DEFAULT: "#f6f7f5", card: "#ffffff", line: "#e2e5e9", sunk: "#eef1f3" },
        accent: { DEFAULT: "#0f766e", strong: "#115e59", soft: "#ccfbf1", wash: "#f0fdfa" },
        good: { DEFAULT: "#15803d", soft: "#dcfce7" },
        neg: { DEFAULT: "#dc2626", strong: "#b91c1c", soft: "#fee2e2" },
        warn: { DEFAULT: "#b45309", soft: "#fef3c7" },
      },
      fontFamily: {
        sans: ["'Segoe UI'", "system-ui", "-apple-system", "Roboto", "Helvetica", "Arial", "sans-serif"],
        mono: ["Consolas", "ui-monospace", "monospace"],
      },
      boxShadow: {
        card: "0 1px 2px rgba(15,23,42,0.04), 0 4px 16px -8px rgba(15,23,42,0.10)",
      },
    },
  },
  plugins: [],
};
