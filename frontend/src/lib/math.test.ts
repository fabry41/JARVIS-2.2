import { describe, expect, it } from "vitest";
import { normalizeMath } from "./math";

describe("normalizeMath", () => {
  it("\\[ … \\] diventa un blocco $$", () => {
    const out = normalizeMath("Formula:\n\\[ P(A|B) = \\frac{P(B|A)}{P(B)} \\]\nfine");
    expect(out).toContain("$$\nP(A|B) = \\frac{P(B|A)}{P(B)}\n$$");
    expect(out).not.toContain("\\[");
  });
  it("\\( … \\) diventa una formula in linea $…$", () => {
    expect(normalizeMath("con \\(x^2 + 1\\) dentro")).toBe("con $x^2 + 1$ dentro");
  });
  it("la riga «[ … ]» con un comando LaTeX diventa un blocco", () => {
    const out = normalizeMath("Formula\n\n[ P(A|B) = \\frac{P(B|A) \\cdot P(A)}{P(B)} ]\n\nSignificato");
    expect(out).toContain("$$\nP(A|B) = \\frac{P(B|A) \\cdot P(A)}{P(B)}\n$$");
  });
  it("non tocca [1], i link e le parentesi quadre senza LaTeX", () => {
    const s = "Vedi [1] e [un link](http://x.it) e [ testo normale tra parentesi ]";
    expect(normalizeMath(s)).toBe(s);
  });
  it("una riga intera «[ testo normale ]» senza LaTeX non diventa una formula", () => {
    const s = "Prima\n\n[ nota a margine senza formule ]\n\nDopo";
    expect(normalizeMath(s)).toBe(s);
  });
  it("non tocca il codice, né a blocchi né in linea", () => {
    const s = "```tex\n\\[ \\frac{a}{b} \\]\n```\ne `\\(x\\)` in linea";
    expect(normalizeMath(s)).toBe(s);
  });
  it("«\\\\[2pt]» (a capo LaTeX) non è un delimitatore", () => {
    const s = "\\begin{aligned} a \\\\[2pt] b \\end{aligned}";
    expect(normalizeMath(s)).toBe(s);
    // con una chiusura \] più avanti, un delimitatore sbagliato la userebbe e cambierebbe il testo
    const t = "A \\\\[2pt] B \\]";
    expect(normalizeMath(t)).toBe(t);
  });
  it("un delimitatore senza chiusura (streaming a metà) resta com'è", () => {
    const s = "ecco \\[ \\frac{a}{b";
    expect(normalizeMath(s)).toBe(s);
  });
  it("più formule nello stesso testo", () => {
    const out = normalizeMath("\\(a\\) e \\(b\\)");
    expect(out).toBe("$a$ e $b$");
  });
  it("testo senza formule: invariato", () => {
    expect(normalizeMath("Solo testo.")).toBe("Solo testo.");
    expect(normalizeMath("")).toBe("");
  });
});
