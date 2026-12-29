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
        marker: v("marker"), "note-1": v("note-1"), "note-2": v("note-2"), "note-3": v("note-3"), "note-4": v("note-4"),
        ok: v("ok"), warn: v("warn"), bad: v("bad"),
        "sql-kw": v("sql-kw"), "sql-fn": v("sql-fn"), "sql-str": v("sql-str"), "sql-num": v("sql-num"),
        "sql-cmt": v("sql-cmt"), "sql-id": v("sql-id"),
      },
      fontFamily: {
        sans: ['"Shantell Sans Variable"', "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ['"JetBrains Mono Variable"', "ui-monospace", "SFMono-Regular", "monospace"],
      },
      // Uneven radii make plain borders look pencilled.
      borderRadius: {
        md: "8px 5px 9px 4px / 5px 9px 4px 8px",
        lg: "12px 8px 14px 7px / 8px 14px 7px 12px",
        xl: "160px 12px 140px 12px / 9px 34px 9px 38px",
        "2xl": "12px 180px 12px 200px / 36px 9px 40px 9px",
      },
      borderWidth: { DEFAULT: "1.5px" },
      boxShadow: { sketch: "3px 4px 0 rgb(var(--shade) / 0.16)", "sketch-lg": "5px 7px 0 rgb(var(--shade) / 0.18)" },
      keyframes: {
        bob: { "0%,100%": { transform: "translateY(0) rotate(-1deg)" }, "50%": { transform: "translateY(-5px) rotate(1.5deg)" } },
        twinkle: { "0%,100%": { opacity: "1" }, "50%": { opacity: "0.25" } },
        hop: { "0%,100%": { transform: "none" }, "30%": { transform: "translateY(-16px) rotate(-5deg)" }, "60%": { transform: "translateY(0) rotate(4deg)" } },
        swipe: { from: { transform: "scaleX(0) rotate(-1deg)" }, to: { transform: "scaleX(1) rotate(-1deg)" } },
        burst: { from: { opacity: "1", transform: "rotate(var(--a)) translateX(6px) scale(.5)" }, to: { opacity: "0", transform: "rotate(var(--a)) translateX(30px) scale(1.2)" } },
        rise: { from: { opacity: "0", transform: "translateY(6px)" }, to: { opacity: "1", transform: "none" } },
        blink: { "0%,49%": { opacity: "1" }, "50%,100%": { opacity: "0" } },
        shimmer: { from: { backgroundPosition: "200% 0" }, to: { backgroundPosition: "-200% 0" } },
        pulseDot: { "0%,100%": { opacity: "0.35" }, "50%": { opacity: "1" } },
      },
      animation: {
        bob: "bob 3.6s ease-in-out infinite",
        twinkle: "twinkle 2.4s ease-in-out infinite",
        hop: "hop 520ms ease-out",
        swipe: "swipe 600ms 150ms cubic-bezier(.3,.7,.2,1) both",
        burst: "burst 700ms ease-out both",
        rise: "rise 260ms cubic-bezier(.2,.7,.2,1) both",
        blink: "blink 1.1s step-end infinite",
        shimmer: "shimmer 2.2s linear infinite",
        "pulse-dot": "pulseDot 1.2s ease-in-out infinite",
      },
    },
  },
  plugins: [],
};
