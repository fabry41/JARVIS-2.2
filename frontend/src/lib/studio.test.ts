import { describe, expect, it } from "vitest";
import { applyAguiEvent, type AguiEvent } from "@/lib/agui";
import {
  deckFlip, deckMark, deckMove, deckProgress, newDeck, newQuiz, parseArtifact, quizFinished, quizNext, quizPick, quizScore,
  reviewCards, wrongQuestions,
} from "@/lib/studio";

const Q = (n: number, correct = "a") => ({ id: `q${n}`, prompt: `Domanda ${n}?`, options: [{ id: "a", text: "uno" }, { id: "b", text: "due" }, { id: "c", text: "tre" }], correct_option_id: correct, explanation: "Perché sì." });
const QUIZ = { type: "quiz", version: 1, title: "Pitagora", language: "italiano", difficulty: "media", questions: [Q(1), Q(2, "b"), Q(3)], meta: { tainted: false } };
const CARDS = { type: "flashcards", version: 1, title: "Termini", cards: [{ id: "c1", front: "F1", back: "B1" }, { id: "c2", front: "F2", back: "B2" }, { id: "c3", front: "F3", back: "B3" }] };

describe("parseArtifact", () => {
  it("accetta quiz e flashcard validi", () => {
    expect(parseArtifact(QUIZ)?.type).toBe("quiz");
    const c = parseArtifact(CARDS);
    expect(c?.type === "flashcards" && c.cards.length).toBe(3);
  });
  it("scarta gli elementi malformati e li conta", () => {
    const bad = { ...QUIZ, questions: [Q(1), { id: "x", prompt: "senza opzioni", options: [] }, { ...Q(3), correct_option_id: "z" }, { ...Q(4), options: [{ id: "a", text: "x" }, { id: "a", text: "y" }] }] };
    const a = parseArtifact(bad);
    expect(a?.type === "quiz" && a.questions.map((q) => q.id)).toEqual(["q1"]);
    expect(a?.discarded).toBe(3);
  });
  it("rifiuta tutto ciò che non è utilizzabile", () => {
    for (const v of [null, undefined, "quiz", 3, [], {}, { type: "quiz", questions: [] }, { type: "flashcards", cards: [{ id: "1", front: "", back: "x" }] }, { type: "altro", cards: [{}] }]) {
      expect(parseArtifact(v)).toBeNull();
    }
  });
  it("tratta i testi come dato: tronca e non esegue nulla", () => {
    const a = parseArtifact({ ...QUIZ, questions: [{ ...Q(1), prompt: "x".repeat(5000) + "<script>alert(1)</script>" }] });
    expect(a?.type === "quiz" && a.questions[0].prompt.length).toBeLessThanOrEqual(600);
  });
  it("difficoltà sconosciuta → media; tetto di elementi", () => {
    expect(parseArtifact({ ...QUIZ, difficulty: "boh" })?.difficulty).toBe("media");
    const many = { ...CARDS, cards: Array.from({ length: 150 }, (_, i) => ({ id: `c${i}`, front: "f", back: "b" })) };
    const a = parseArtifact(many);
    expect(a?.type === "flashcards" && a.cards.length).toBe(100);
  });
});

describe("quiz", () => {
  const qs = QUIZ.questions;
  it("si risponde una volta sola, poi si avanza", () => {
    let s = quizPick(newQuiz(), qs, "b");
    expect(s.picks.q1).toBe("b");
    expect(quizPick(s, qs, "a")).toBe(s); // risposta già data: invariata
    s = quizNext(s, qs);
    expect(s.index).toBe(1);
  });
  it("non si avanza senza rispondere e non si sceglie un'opzione inesistente", () => {
    const s = newQuiz();
    expect(quizNext(s, qs)).toBe(s);
    expect(quizPick(s, qs, "zzz")).toBe(s);
  });
  it("punteggio, errori e fine", () => {
    let s = newQuiz();
    for (const pick of ["a", "a", "c"]) { s = quizPick(s, qs, pick); s = quizNext(s, qs); }
    expect(quizFinished(s, qs)).toBe(true);
    expect(quizScore(s, qs)).toEqual({ correct: 1, answered: 3, total: 3, percent: 33 });
    expect(wrongQuestions(s, qs).map((q) => q.id)).toEqual(["q2", "q3"]);
  });
  it("non supera la fine", () => {
    let s = newQuiz();
    for (const q of qs) { s = quizNext(quizPick(s, qs, q.correct_option_id), qs); }
    expect(quizNext(s, qs).index).toBe(3);
    expect(quizScore(s, qs).percent).toBe(100);
  });
});

describe("flashcard", () => {
  const cards = CARDS.cards;
  it("gira e, cambiando carta, torna sul fronte", () => {
    let s = deckFlip(newDeck());
    expect(s.flipped).toBe(true);
    s = deckMove(s, 1, cards.length);
    expect(s).toMatchObject({ index: 1, flipped: false });
  });
  it("non esce dai limiti", () => {
    const s = newDeck();
    expect(deckMove(s, -1, 3)).toBe(s);
    expect(deckMove({ ...s, index: 2 }, 1, 3).index).toBe(2);
  });
  it("segna e avanza; ripasso delle sole da rivedere", () => {
    let s = deckMark(newDeck(), cards, "review");
    s = deckMark(s, cards, "known");
    s = deckMark(s, cards, "review");
    expect(deckProgress(s, cards)).toEqual({ known: 1, review: 2, left: 0 });
    expect(reviewCards(s, cards).map((c) => c.id)).toEqual(["c1", "c3"]);
  });
  it("cambiare idea su una carta non la conta due volte", () => {
    let s = deckMark(newDeck(), cards, "review");
    s = deckMove(s, -1, 3);
    s = deckMark(s, cards, "known");
    expect(deckProgress(s, cards)).toEqual({ known: 1, review: 0, left: 2 });
  });
});

describe("evento AG-UI artifact", () => {
  const start: AguiEvent = { event: "run_started", run_id: "r1", chat_id: "c1", seq: 1, model: "m", tools: [] };
  it("lo stato iniziale non ha artefatti e l'evento li accumula", () => {
    let st = applyAguiEvent(null, start)!;
    expect(st.artifacts).toEqual([]);
    st = applyAguiEvent(st, { event: "artifact", run_id: "r1", seq: 2, action_id: "a1", kind: "quiz", artifact: QUIZ })!;
    expect(st.artifacts).toHaveLength(1);
    expect(st.artifacts[0]).toMatchObject({ actionId: "a1", kind: "quiz" });
  });
  it("ignora duplicati, run diverse e contenuti vuoti; lo stesso action_id sostituisce", () => {
    let st = applyAguiEvent(null, start)!;
    const ev: AguiEvent = { event: "artifact", run_id: "r1", seq: 2, action_id: "a1", kind: "quiz", artifact: QUIZ };
    st = applyAguiEvent(st, ev)!;
    expect(applyAguiEvent(st, ev)).toBe(st);
    expect(applyAguiEvent(st, { ...ev, seq: 3, run_id: "altra" })).toBe(st);
    expect(applyAguiEvent(st, { ...ev, seq: 3, artifact: {} })!.artifacts).toHaveLength(1);
    st = applyAguiEvent(st, { ...ev, seq: 4, artifact: CARDS, kind: "flashcards" })!;
    expect(st.artifacts).toHaveLength(1);
    expect(st.artifacts[0].kind).toBe("flashcards");
  });
});
