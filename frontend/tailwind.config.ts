import type { Config } from "tailwindcss";

/**
 * JARVIS 2.2 — Design System v2
 *
 * I NOMI dei token (surface, border, accent, text, status) sono invariati: tutti i componenti
 * esistenti (chat, diagnostica, onboarding…) si aggiornano da soli. Cambiano i valori e si
 * aggiungono token nuovi (easing, ombre, keyframes).
 *
 * Principi (Emil Kowalski / Impeccable):
 * - easing "out" forte per tutto ciò che entra o risponde a un gesto; mai ease-in per la UI;
 * - durate brevi: 150–200ms per micro-interazioni, ≤300ms per pannelli;
 * - superfici separate da bordi sottili (white/5) e da luminosità, non da ombre pesanti.
 */
const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        surface: {
          DEFAULT: "#0e0e11", // base app
          sunken: "#09090b", // sotto la base (code block, console)
          raised: "#141418", // sidebar, card
          overlay: "#1b1b20", // input, bubble, hover forte
          subtle: "#2a2a31", // controlli disabilitati, divisori forti
        },
        border: {
          DEFAULT: "rgba(255,255,255,0.06)",
          subtle: "rgba(255,255,255,0.04)",
          strong: "rgba(255,255,255,0.12)",
        },
        accent: {
          DEFAULT: "#6366f1", // indigo-500
          hover: "#818cf8", // indigo-400
          muted: "rgba(99,102,241,0.15)",
          soft: "rgba(99,102,241,0.08)",
          glow: "rgba(99,102,241,0.35)",
        },
        text: {
          primary: "#f4f4f5",
          secondary: "#a1a1aa",
          muted: "#8a8a94", // più chiaro del vecchio #71717a: contrasto AA su surface
        },
        status: {
          ok: "#34d399",
          warn: "#fbbf24",
          error: "#f87171",
        },
      },
      fontFamily: {
        // Le variabili CSS arrivano da next/font in layout.tsx
        sans: ["var(--font-sans)", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["var(--font-mono)", "ui-monospace", "SFMono-Regular", "monospace"],
      },
      fontSize: {
        "2xs": ["0.65rem", { lineHeight: "1rem" }],
      },
      borderRadius: {
        DEFAULT: "0.5rem",
      },
      transitionTimingFunction: {
        // Curve "out" forti: partenza immediata, arrivo morbido. Le curve CSS di default sono troppo deboli.
        "out-strong": "cubic-bezier(0.23, 1, 0.32, 1)",
        "out-expo": "cubic-bezier(0.16, 1, 0.3, 1)",
        "in-out-strong": "cubic-bezier(0.77, 0, 0.175, 1)",
      },
      boxShadow: {
        panel: "0 24px 48px -12px rgba(0,0,0,0.6), 0 0 0 1px rgba(255,255,255,0.05)",
        popover: "0 12px 32px -8px rgba(0,0,0,0.6), 0 0 0 1px rgba(255,255,255,0.06)",
        glow: "0 0 24px -4px rgba(99,102,241,0.45)",
        "inset-hi": "inset 0 1px 0 rgba(255,255,255,0.08)",
      },
      keyframes: {
        "fade-in": {
          from: { opacity: "0", transform: "translateY(4px)" },
          to: { opacity: "1", transform: "translateY(0)" },
        },
        "pop-in": {
          from: { opacity: "0", transform: "scale(0.96)" },
          to: { opacity: "1", transform: "scale(1)" },
        },
        "slide-in": {
          from: { transform: "translateX(-100%)" },
          to: { transform: "translateX(0)" },
        },
        "pulse-dot": {
          "0%, 100%": { opacity: "1" },
          "50%": { opacity: "0.3" },
        },
        shimmer: {
          from: { backgroundPosition: "200% 0" },
          to: { backgroundPosition: "-200% 0" },
        },
        // Thinking Orb: rotazione del gradiente, "respiro" dell'alone, deriva del riflesso
        "orb-spin": {
          from: { transform: "rotate(0deg)" },
          to: { transform: "rotate(360deg)" },
        },
        "orb-breathe": {
          "0%, 100%": { transform: "scale(0.85)", opacity: "0.5" },
          "50%": { transform: "scale(1.1)", opacity: "1" },
        },
        "orb-drift": {
          "0%, 100%": { transform: "translate(0, 0) scale(1)" },
          "33%": { transform: "translate(38%, 18%) scale(0.85)" },
          "66%": { transform: "translate(12%, 46%) scale(1.1)" },
        },
      },
      animation: {
        "fade-in": "fade-in 0.2s cubic-bezier(0.23, 1, 0.32, 1)",
        "pop-in": "pop-in 0.2s cubic-bezier(0.23, 1, 0.32, 1)",
        "slide-in": "slide-in 0.25s cubic-bezier(0.23, 1, 0.32, 1)",
        "pulse-dot": "pulse-dot 1.2s ease-in-out infinite",
        shimmer: "shimmer 3s linear infinite",
        "orb-spin": "orb-spin 6s linear infinite",
        "orb-breathe": "orb-breathe 2.6s ease-in-out infinite",
        "orb-drift": "orb-drift 5s ease-in-out infinite",
      },
    },
  },
  plugins: [],
};

export default config;
