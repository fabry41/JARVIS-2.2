// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import MarkdownRenderer from "./MarkdownRenderer";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLElement; let root: Root;
beforeEach(() => { host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host); });
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });
// Testo visibile fuori dalle formule: KaTeX tiene il LaTeX anche nell'annotazione MathML nascosta.
const outsideMath = () => { const c = host.cloneNode(true) as HTMLElement; c.querySelectorAll(".katex, .katex-display").forEach((n) => n.remove()); return c.textContent ?? ""; };
const show = async (content: string) => { await act(async () => { root.render(<MarkdownRenderer content={content} />); }); };

describe("formule nel messaggio", () => {
  it("\\[ … \\] viene disegnata come formula, non resta testo grezzo", async () => {
    await show("Formula\n\n\\[ P(A|B) = \\frac{P(B|A) \\cdot P(A)}{P(B)} \\]\n");
    expect(host.querySelector(".katex-display")).not.toBeNull();
    expect(outsideMath()).not.toContain("\\frac");
  });
  it("la riga «[ … ]» con LaTeX viene disegnata", async () => {
    await show("Formula\n\n[ P(A|B) = \\frac{P(B|A) \\cdot P(A)}{P(B)} ]\n");
    expect(host.querySelector(".katex")).not.toBeNull();
    expect(outsideMath()).not.toContain("\\frac");
  });
  it("\\( … \\) in linea", async () => {
    await show("vale \\(x^2\\) sempre");
    expect(host.querySelector(".katex")).not.toBeNull();
    expect(host.querySelector(".katex-display")).toBeNull();
  });
  it("$$ … $$ su più righe continua a funzionare", async () => {
    await show("$$\n\\frac{a}{b}\n$$");
    expect(host.querySelector(".katex-display")).not.toBeNull();
  });
  it("il codice con LaTeX resta codice", async () => {
    await show("```tex\n\\[ \\frac{a}{b} \\]\n```");
    expect(host.querySelector(".katex")).toBeNull();
    expect(host.textContent).toContain("\\frac{a}{b}");
  });
});
