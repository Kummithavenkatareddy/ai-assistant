/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        graphite: {
          950: "#0B0D10", // Base application background
          900: "#11151A", // Primary surface
          850: "#171C23", // Elevated surface / cards
          800: "#1D242D", // Secondary interactive
          750: "#232B36", // Intermediate elevated
          700: "#29323E", // Borders & subtle dividers
          600: "#384353", // Active borders / subtle focus
        },
        "muted-blue": {
          300: "#B0CBE6",
          400: "#6E9BCB", // Active blue
          500: "#527EAD", // Primary muted blue accent
          600: "#41678E",
          700: "#32506F",
          800: "#233950",
          900: "#152230",
        },
        "sam-text": {
          primary: "#E5EAF0",
          secondary: "#929CAA",
          muted: "#636F7F",
        },
        status: {
          "success-bg": "#15241D",
          "success-border": "#2E5E4E",
          "success-text": "#4ADE80",
          "warning-bg": "#2B2313",
          "warning-border": "#6E562A",
          "warning-text": "#FBBF24",
          "error-bg": "#2A1616",
          "error-border": "#6E2D2D",
          "error-text": "#F87171",
        },
      },
      fontFamily: {
        sans: ["'Plus Jakarta Sans'", "system-ui", "-apple-system", "sans-serif"],
        mono: ["'JetBrains Mono'", "monospace"],
      },
    },
  },
  plugins: [],
}
