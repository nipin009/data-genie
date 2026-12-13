/** @type {import('tailwindcss').Config} */
// Colors are CSS variables (see app/globals.css) so light and dark themes share one palette.
const v = (name) => `rgb(var(--${name}) / <alpha-value>)`;
module.exports = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        ink: v("ink"), "surface-1": v("surface-1"), "surface-2": v("surface-2"), "surface-3": v("surface-3"),
        line: v("line"), "line-strong": v("line-strong"),
        fg: v("fg"), "fg-muted": v("fg-muted"), "fg-subtle": v("fg-subtle"),
        accent: v("accent"), "accent-fg": v("accent-fg"), "accent-ink": v("accent-ink"),
        ok: v("ok"), warn: v("warn"), bad: v("bad"),
        "sql-kw": v("sql-kw"), "sql-fn": v("sql-fn"), "sql-str": v("sql-str"), "sql-num": v("sql-num"),
        "sql-cmt": v("sql-cmt"), "sql-id": v("sql-id"),
      },
      fontFamily: {
        sans: ['"Inter Variable"', "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ['"JetBrains Mono Variable"', "ui-monospace", "SFMono-Regular", "monospace"],
      },
      keyframes: {
        rise: { from: { opacity: "0", transform: "translateY(6px)" }, to: { opacity: "1", transform: "none" } },
        blink: { "0%,49%": { opacity: "1" }, "50%,100%": { opacity: "0" } },
        shimmer: { from: { backgroundPosition: "200% 0" }, to: { backgroundPosition: "-200% 0" } },
        pulseDot: { "0%,100%": { opacity: "0.35" }, "50%": { opacity: "1" } },
      },
      animation: {
        rise: "rise 260ms cubic-bezier(.2,.7,.2,1) both",
        blink: "blink 1.1s step-end infinite",
        shimmer: "shimmer 2.2s linear infinite",
        "pulse-dot": "pulseDot 1.2s ease-in-out infinite",
      },
    },
  },
  plugins: [],
};
