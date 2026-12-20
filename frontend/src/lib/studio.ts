/**
 * JARVIS 2.2 — Studio interattivo (Blocco 7.6): logica PURA di quiz e flashcard (nessun React, nessuna rete).
 * `parseArtifact` convalida ciò che arriva dallo stream (dato di terzi: mai fidarsi della forma); i riduttori
 * portano lo stato di una sessione di studio da un'azione dell'utente alla successiva.
 */
import type { Flashcard, GenResult, QuizQuestion } from "@/lib/knowledge";

export const ARTIFACT_VERSION = 1;
export const ARTIFACT_MAX_ITEMS = 100;

function obj(v: unknown): Record<string, unknown> {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}
function text(v: unknown, max: number): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

function parseSource(v: unknown): { title: string; where: string } | undefined {
  const o = obj(v);
  const title = text(o.title, 200);
  return title ? { title, where: text(o.where, 200) } : undefined;
}

function parseQuestion(v: unknown): QuizQuestion | null {
  const o = obj(v);
  const id = text(o.id, 40);
  const prompt = text(o.prompt, 600).trim();
  const options = (Array.isArray(o.options) ? o.options : [])
    .map((x) => ({ id: text(obj(x).id, 20), text: text(obj(x).text, 400).trim() }))
    .filter((x) => x.id && x.text);
  const correct = text(o.correct_option_id, 20);
  if (!id || !prompt || options.length < 2 || new Set(options.map((x) => x.id)).size !== options.length) return null;
  if (!options.some((x) => x.id === correct)) return null;
  const hint = text(o.hint, 300).trim();
  const source = parseSource(o.source);
  return { id, prompt, options, correct_option_id: correct, explanation: text(o.explanation, 800), ...(hint ? { hint } : {}), ...(source ? { source } : {}) };
}

function parseCard(v: unknown): Flashcard | null {
  const o = obj(v);
  const id = text(o.id, 40);
  const front = text(o.front, 400).trim();
  const back = text(o.back, 1200).trim();
  if (!id || !front || !back) return null;
  const hint = text(o.hint, 300).trim();
  const source = parseSource(o.source);
  return { id, front, back, ...(hint ? { hint } : {}), ...(source ? { source } : {}) };
}

/** Artefatto valido (almeno un elemento utilizzabile) oppure null. Scarta gli elementi malformati e conta quanti. */
export function parseArtifact(raw: unknown): (GenResult & { discarded: number }) | null {
  const o = obj(raw);
  const base = { version: typeof o.version === "number" ? o.version : ARTIFACT_VERSION, title: text(o.title, 200) || "Studio", language: text(o.language, 40), difficulty: (["facile", "media", "difficile"].includes(text(o.difficulty, 20)) ? text(o.difficulty, 20) : "media") as "facile" | "media" | "difficile" };
  const meta = { requested: 0, returned: 0, dropped: 0, problems: [], model: "", calls: 0, tokens_in: 0, tokens_out: 0, tainted: false, taint_reasons: [], ...obj(o.meta) } as GenResult["meta"];
  if (o.type === "quiz" && Array.isArray(o.questions)) {
    const all = o.questions.slice(0, ARTIFACT_MAX_ITEMS).map(parseQuestion);
    const questions = all.filter((q): q is QuizQuestion => q !== null);
    return questions.length ? { type: "quiz", ...base, questions, meta, discarded: all.length - questions.length } : null;
  }
  if (o.type === "flashcards" && Array.isArray(o.cards)) {
    const all = o.cards.slice(0, ARTIFACT_MAX_ITEMS).map(parseCard);
    const cards = all.filter((c): c is Flashcard => c !== null);
    return cards.length ? { type: "flashcards", ...base, cards, meta, discarded: all.length - cards.length } : null;
  }
  return null;
}

// ------------------------------------------------------------------------------------------------ quiz

export interface QuizState {
  index: number;
  /** domanda → opzione scelta (una sola scelta: la risposta data non si cambia). */
  picks: Record<string, string>;
}

export const newQuiz = (): QuizState => ({ index: 0, picks: {} });

export function quizPick(state: QuizState, questions: QuizQuestion[], optionId: string): QuizState {
  const q = questions[state.index];
  if (!q || state.picks[q.id] !== undefined || !q.options.some((o) => o.id === optionId)) return state;
  return { ...state, picks: { ...state.picks, [q.id]: optionId } };
}

export function quizNext(state: QuizState, questions: QuizQuestion[]): QuizState {
  const q = questions[state.index];
  if (!q || state.picks[q.id] === undefined) return state; // prima si risponde
  return { ...state, index: Math.min(state.index + 1, questions.length) };
}

export const quizFinished = (state: QuizState, questions: QuizQuestion[]): boolean => state.index >= questions.length;

export function quizScore(state: QuizState, questions: QuizQuestion[]): { correct: number; answered: number; total: number; percent: number } {
  let correct = 0;
  let answered = 0;
  for (const q of questions) {
    const p = state.picks[q.id];
    if (p === undefined) continue;
    answered += 1;
    if (p === q.correct_option_id) correct += 1;
  }
  return { correct, answered, total: questions.length, percent: questions.length ? Math.round((correct / questions.length) * 100) : 0 };
}

export const wrongQuestions = (state: QuizState, questions: QuizQuestion[]): QuizQuestion[] =>
  questions.filter((q) => state.picks[q.id] !== undefined && state.picks[q.id] !== q.correct_option_id);

// -------------------------------------------------------------------------------------------- flashcard

export type Mark = "known" | "review";
export interface DeckState {
  index: number;
  flipped: boolean;
  marks: Record<string, Mark>;
}

export const newDeck = (): DeckState => ({ index: 0, flipped: false, marks: {} });

export const deckFlip = (s: DeckState): DeckState => ({ ...s, flipped: !s.flipped });

export function deckMove(s: DeckState, delta: number, total: number): DeckState {
  const index = Math.max(0, Math.min(total - 1, s.index + delta));
  return index === s.index ? s : { ...s, index, flipped: false };
}

export function deckMark(s: DeckState, cards: Flashcard[], mark: Mark): DeckState {
  const c = cards[s.index];
  if (!c) return s;
  const marks = { ...s.marks, [c.id]: mark };
  return deckMove({ ...s, marks }, 1, cards.length);
}

export function deckProgress(s: DeckState, cards: Flashcard[]): { known: number; review: number; left: number } {
  let known = 0;
  let review = 0;
  for (const c of cards) {
    if (s.marks[c.id] === "known") known += 1;
    else if (s.marks[c.id] === "review") review += 1;
  }
  return { known, review, left: cards.length - known - review };
}

export const reviewCards = (s: DeckState, cards: Flashcard[]): Flashcard[] => cards.filter((c) => s.marks[c.id] === "review");
