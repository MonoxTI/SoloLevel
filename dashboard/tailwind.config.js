/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./app/**/*.{ts,tsx,js,jsx}",
    "./components/**/*.{ts,tsx,js,jsx}",
    "./lib/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        // Backgrounds
        bg:             "#0a0c0f",
        "bg-2":         "#0f1218",
        "bg-3":         "#161b22",
        "bg-4":         "#1c2330",
        // Borders
        border:         "#1e242c",
        // Text
        ink:            "#c8d4e0",
        "ink-2":        "#6b7a8d",
        "ink-3":        "#3d4a58",
        muted:          "#6b7a8d",
        // Accent — cyan
        cyan:           "#00d4ff",
        "cyan-muted":   "#0d2535",
        "cyan-dim":     "#007a99",
        // Status
        green:          "#00e676",
        "green-muted":  "#0d2a1a",
        red:            "#ff4444",
        "red-muted":    "#2a0d0d",
        yellow:         "#ffd700",
        "yellow-muted": "#2a2000",
        purple:         "#b388ff",
        "purple-muted": "#1e1535",
      },
      fontFamily: {
        mono:    ["'Courier New'", "Consolas", "monospace"],
        display: ["Impact", "'Arial Black'", "sans-serif"],
      },
    },
  },
  plugins: [],
};