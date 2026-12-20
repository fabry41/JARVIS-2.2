// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import StudioArtifact from "./StudioArtifact";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const Q = (n: number, correct = "a") => ({ id: `q${n}`, prompt: `Domanda ${n}?`, options: [{ id: "a", text: "uno" }, { id: "b", text: "due" }], correct_option_id: correct, explanation: `Spiegazione ${n}.`, source: { title: "manuale.pdf", where: "p. 3" } });
const QUIZ = { type: "quiz", version: 1, title: "Pitagora", difficulty: "media", questions: [Q(1), Q(2, "b")], meta: { tainted: false } };
const CARDS = { type: "flashcards", version: 1, title: "Termini", difficulty: "facile", cards: [{ id: "c1", front: "Fronte uno", back: "Retro uno" }, { id: "c2", front: "Fronte due", back: "Retro due" }], meta: { tainted: false } };

let host: HTMLElement;
let root: Root;
const mount = async (raw: unknown) => { await act(async () => { root.render(<StudioArtifact raw={raw} />); }); };
const $ = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const click = async (id: string) => { await act(async () => { $(id)!.click(); }); };

beforeEach(() => { host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host); });
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

describe("StudioArtifact — contenuto non valido", () => {
  it("mostra un avviso e non va in errore", async () => {
    await mount({ type: "quiz", questions: "no" });
    expect($("artifact-invalid")).not.toBeNull();
    expect($("studio-artifact")).toBeNull();
  });
});

describe("StudioArtifact — quiz", () => {
  it("risposta, correzione con spiegazione e fonte, avanti bloccato prima di rispondere", async () => {
    await mount(QUIZ);
    expect($("quiz-progress")!.textContent).toContain("Domanda 1 di 2");
    expect(($("quiz-next") as HTMLButtonElement).disabled).toBe(true);
    await click("opt-b");
    expect($("opt-b")!.dataset.state).toBe("wrong");
    expect($("opt-a")!.dataset.state).toBe("correct");
    expect($("quiz-feedback")!.textContent).toContain("Sbagliato. Spiegazione 1.");
    expect($("quiz-feedback")!.textContent).toContain("manuale.pdf, p. 3");
    expect(($("opt-a") as HTMLButtonElement).disabled).toBe(true);
  });
  it("percorso completo: punteggio, rifai gli errori, ricomincia", async () => {
    await mount(QUIZ);
    await click("opt-b"); await click("quiz-next");   // q1 sbagliata
    expect($("quiz-next")!.textContent).toBe("Vedi il risultato");
    await click("opt-b"); await click("quiz-next");   // q2 giusta
    expect($("quiz-result")!.textContent).toContain("1/2");
    expect($("quiz-result")!.textContent).toContain("50% corrette");
    const redo = Array.from(host.querySelectorAll("button")).find((b) => b.textContent?.includes("Rifai gli errori")) as HTMLElement;
    await act(async () => { redo.click(); });
    expect($("quiz-progress")!.textContent).toContain("Domanda 1 di 1");
    expect($("quiz-card")!.textContent).toContain("Domanda 1?");
    await click("opt-a"); await click("quiz-next");
    expect($("quiz-result")!.textContent).toContain("1/1");
    expect($("quiz-result")!.textContent).toContain("giro 2");
    const again = Array.from(host.querySelectorAll("button")).find((b) => b.textContent === "Ricomincia") as HTMLElement;
    await act(async () => { again.click(); });
    expect($("quiz-progress")!.textContent).toContain("Domanda 1 di 2");
  });
  it("segnala il materiale sospetto e gli elementi scartati", async () => {
    await mount({ ...QUIZ, questions: [Q(1), { id: "x" }], meta: { tainted: true } });
    expect(host.textContent).toContain("frasi simili a istruzioni");
    expect(host.textContent).toContain("1 elementi non validi ignorati");
  });
});

describe("StudioArtifact — flashcard 3D", () => {
  it("la carta ruota in 3D e le facce hanno backface nascosto", async () => {
    await mount(CARDS);
    const card = $("flip-card")!;
    expect(card.style.transformStyle).toBe("preserve-3d");
    expect(card.style.transform).toBe("rotateY(0deg)");
    expect($("face-front")!.style.backfaceVisibility).toBe("hidden");
    expect($("face-back")!.style.transform).toBe("rotateY(180deg)");
    expect($("face-back")!.getAttribute("aria-hidden")).toBe("true");
    await click("flip-card");
    expect(card.style.transform).toBe("rotateY(180deg)");
    expect(card.getAttribute("aria-pressed")).toBe("true");
    expect($("face-back")!.getAttribute("aria-hidden")).toBe("false");
    expect($("face-front")!.getAttribute("aria-hidden")).toBe("true");
  });
  it("cambiando carta si torna sul fronte; i pulsanti rispettano i limiti", async () => {
    await mount(CARDS);
    expect(($("deck-prev") as HTMLButtonElement).disabled).toBe(true);
    await click("flip-card");
    await click("deck-next");
    expect($("flip-card")!.style.transform).toBe("rotateY(0deg)");
    expect($("deck-progress")!.textContent).toContain("Carta 2 di 2");
    expect(($("deck-next") as HTMLButtonElement).disabled).toBe(true);
  });
  it("frecce da tastiera", async () => {
    await mount(CARDS);
    await act(async () => { $("flip-card")!.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true })); });
    expect($("deck-progress")!.textContent).toContain("Carta 2 di 2");
    await act(async () => { $("flip-card")!.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true })); });
    expect($("deck-progress")!.textContent).toContain("Carta 1 di 2");
  });
  it("segna le carte, a fine giro ripassa solo quelle da rivedere", async () => {
    await mount(CARDS);
    await click("mark-review");
    await click("mark-known");
    expect($("deck-done")!.textContent).toContain("1 sapute, 1 da rivedere");
    const redo = Array.from(host.querySelectorAll("button")).find((b) => b.textContent?.includes("Ripassa")) as HTMLElement;
    await act(async () => { redo.click(); });
    expect($("deck-progress")!.textContent).toContain("Carta 1 di 1");
    expect($("face-front")!.textContent).toContain("Fronte uno");
  });
});
