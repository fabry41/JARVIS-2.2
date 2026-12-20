"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import type { Flashcard, GenResult, QuizQuestion } from "@/lib/knowledge";
import {
  deckFlip, deckMark, deckMove, deckProgress, newDeck, newQuiz, parseArtifact, quizFinished, quizNext, quizPick, quizScore,
  reviewCards, wrongQuestions,
} from "@/lib/studio";

/** Animazioni 3D spente se l'utente preferisce meno movimento (il contenuto resta identico). */
function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReduced(mq.matches);
    const on = (e: MediaQueryListEvent) => setReduced(e.matches);
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return reduced;
}

/** Scheda interattiva di un quiz o di un set di flashcard. `raw` è convalidato: un contenuto malformato non rompe la chat. */
export default function StudioArtifact({ raw }: { raw: unknown }) {
  const artifact = useMemo(() => parseArtifact(raw), [raw]);
  if (!artifact) return <p className="text-xs text-status-warn" data-testid="artifact-invalid">Il contenuto di studio non è valido e non può essere mostrato.</p>;
  return (
    <section className="rounded-xl border border-border bg-surface-raised p-3 sm:p-4" aria-label={artifact.title} data-testid="studio-artifact" data-kind={artifact.type}>
      <header className="mb-3">
        <h3 className="text-sm font-semibold text-text-primary">{artifact.title}</h3>
        <p className="text-2xs text-text-muted">
          {artifact.type === "quiz" ? `${artifact.questions.length} domande` : `${artifact.cards.length} carte`} · difficoltà {artifact.difficulty}
          {artifact.discarded > 0 && ` · ${artifact.discarded} elementi non validi ignorati`}
        </p>
        {artifact.meta.tainted && <p className="text-2xs text-status-warn">Il materiale conteneva frasi simili a istruzioni: rileggi con attenzione.</p>}
      </header>
      {artifact.type === "quiz" ? <QuizDeck questions={artifact.questions} /> : <FlashDeck cards={artifact.cards} />}
    </section>
  );
}

// ------------------------------------------------------------------------------------------------ quiz

export function QuizDeck({ questions: initial }: { questions: QuizQuestion[] }) {
  const reduced = useReducedMotion();
  const [questions, setQuestions] = useState(initial);
  const [state, setState] = useState(newQuiz);
  const [round, setRound] = useState(1);

  if (quizFinished(state, questions)) {
    const sc = quizScore(state, questions);
    const wrong = wrongQuestions(state, questions);
    return (
      <div className="space-y-3 text-center" data-testid="quiz-result" aria-live="polite">
        <p className="text-3xl font-semibold text-text-primary">{sc.correct}/{sc.total}</p>
        <p className="text-xs text-text-muted">{sc.percent}% corrette{round > 1 ? ` · giro ${round}` : ""}</p>
        <div className="flex flex-wrap justify-center gap-2">
          {wrong.length > 0 && (
            <button type="button" className="rounded-md border border-border px-3 py-1.5 text-xs text-text-secondary hover:bg-white/5"
              onClick={() => { setQuestions(wrong); setState(newQuiz()); setRound((r) => r + 1); }}>
              Rifai gli errori ({wrong.length})
            </button>
          )}
          <button type="button" className="rounded-md border border-border px-3 py-1.5 text-xs text-text-secondary hover:bg-white/5"
            onClick={() => { setQuestions(initial); setState(newQuiz()); setRound(1); }}>
            Ricomincia
          </button>
        </div>
      </div>
    );
  }

  const q = questions[state.index];
  const picked = state.picks[q.id];
  const answered = picked !== undefined;
  const last = state.index === questions.length - 1;
  return (
    <div className="space-y-3">
      <p className="text-2xs text-text-muted" data-testid="quiz-progress">Domanda {state.index + 1} di {questions.length}</p>
      <div style={{ perspective: "900px" }}>
        <div
          key={`${round}-${q.id}`}
          data-testid="quiz-card"
          className="space-y-2 rounded-lg border border-border bg-black/20 p-3 shadow-lg"
          style={reduced ? undefined : { animation: "studio-in 380ms cubic-bezier(.2,.8,.2,1) both", transformOrigin: "50% 0%" }}
        >
          <p className="text-sm font-medium text-text-primary">{q.prompt}</p>
          {!answered && q.hint && <p className="text-2xs text-text-muted">Indizio: {q.hint}</p>}
          <div className="space-y-1.5" role="group" aria-label="Opzioni">
            {q.options.map((o) => {
              const correct = o.id === q.correct_option_id;
              const tone = !answered ? "border-border hover:bg-white/5" : correct ? "border-status-ok bg-status-ok/10" : o.id === picked ? "border-status-error bg-status-error/10" : "border-border opacity-60";
              return (
                <button key={o.id} type="button" disabled={answered} data-testid={`opt-${o.id}`} data-state={answered ? (correct ? "correct" : o.id === picked ? "wrong" : "idle") : "idle"}
                  onClick={() => setState((s) => quizPick(s, questions, o.id))}
                  className={`block w-full rounded-md border px-3 py-1.5 text-left text-xs text-text-secondary transition-colors ${tone}`}>
                  {o.text}
                </button>
              );
            })}
          </div>
          {answered && (
            <p className="text-xs text-text-secondary" aria-live="polite" data-testid="quiz-feedback">
              {picked === q.correct_option_id ? "Giusto. " : "Sbagliato. "}{q.explanation}
              {q.source && <span className="text-text-muted"> ({q.source.title}{q.source.where && `, ${q.source.where}`})</span>}
            </p>
          )}
        </div>
      </div>
      <div className="flex justify-end">
        <button type="button" disabled={!answered} data-testid="quiz-next" onClick={() => setState((s) => quizNext(s, questions))}
          className="rounded-md border border-border px-3 py-1.5 text-xs text-text-secondary hover:bg-white/5 disabled:opacity-40">
          {last ? "Vedi il risultato" : "Avanti"}
        </button>
      </div>
      <style>{KEYFRAMES}</style>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ flashcard

export function FlashDeck({ cards: initial }: { cards: Flashcard[] }) {
  const reduced = useReducedMotion();
  const [cards, setCards] = useState(initial);
  const [state, setState] = useState(newDeck);
  const ref = useRef<HTMLDivElement>(null);
  const card = cards[state.index];
  const prog = deckProgress(state, cards);
  const done = prog.left === 0;
  const review = reviewCards(state, cards);

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowRight") { e.preventDefault(); setState((s) => deckMove(s, 1, cards.length)); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); setState((s) => deckMove(s, -1, cards.length)); }
  };

  return (
    <div className="space-y-3" ref={ref} onKeyDown={onKey}>
      <p className="text-2xs text-text-muted" data-testid="deck-progress">
        Carta {state.index + 1} di {cards.length} · {prog.known} sapute · {prog.review} da rivedere
      </p>
      <div style={{ perspective: "1000px" }}>
        <button
          type="button" data-testid="flip-card" aria-pressed={state.flipped} aria-label={state.flipped ? "Mostra il fronte" : "Mostra il retro"}
          onClick={() => setState(deckFlip)}
          className="relative block min-h-[150px] w-full cursor-pointer text-left"
          style={{ transformStyle: "preserve-3d", transition: reduced ? "none" : "transform 600ms cubic-bezier(.2,.8,.2,1)", transform: state.flipped ? "rotateY(180deg)" : "rotateY(0deg)" }}
        >
          <Face testId="face-front" label="Fronte" hidden={state.flipped}>
            <span className="text-sm text-text-primary">{card.front}</span>
            {card.hint && <span className="mt-2 block text-2xs text-text-muted">Indizio: {card.hint}</span>}
          </Face>
          <Face testId="face-back" label="Retro" back hidden={!state.flipped}>
            <span className="text-sm text-text-primary">{card.back}</span>
            {card.source && <span className="mt-2 block text-2xs text-text-muted">{card.source.title}{card.source.where && `, ${card.source.where}`}</span>}
          </Face>
        </button>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-1.5">
          <button type="button" data-testid="deck-prev" disabled={state.index === 0} onClick={() => setState((s) => deckMove(s, -1, cards.length))}
            className="rounded-md border border-border px-2.5 py-1.5 text-xs text-text-secondary hover:bg-white/5 disabled:opacity-40">Indietro</button>
          <button type="button" data-testid="deck-next" disabled={state.index === cards.length - 1} onClick={() => setState((s) => deckMove(s, 1, cards.length))}
            className="rounded-md border border-border px-2.5 py-1.5 text-xs text-text-secondary hover:bg-white/5 disabled:opacity-40">Avanti</button>
        </div>
        <div className="flex gap-1.5">
          <button type="button" data-testid="mark-review" onClick={() => setState((s) => deckMark(s, cards, "review"))}
            className="rounded-md border border-status-warn/50 px-2.5 py-1.5 text-xs text-text-secondary hover:bg-white/5">Da rivedere</button>
          <button type="button" data-testid="mark-known" onClick={() => setState((s) => deckMark(s, cards, "known"))}
            className="rounded-md border border-status-ok/50 px-2.5 py-1.5 text-xs text-text-secondary hover:bg-white/5">La sapevo</button>
        </div>
      </div>
      {done && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-text-secondary" data-testid="deck-done" aria-live="polite">
          <span>Giro completato: {prog.known} sapute, {prog.review} da rivedere.</span>
          {review.length > 0 && (
            <button type="button" className="rounded-md border border-border px-2.5 py-1 hover:bg-white/5" onClick={() => { setCards(review); setState(newDeck()); }}>
              Ripassa quelle da rivedere ({review.length})
            </button>
          )}
          <button type="button" className="rounded-md border border-border px-2.5 py-1 hover:bg-white/5" onClick={() => { setCards(initial); setState(newDeck()); }}>Ricomincia</button>
        </div>
      )}
    </div>
  );
}

function Face({ children, label, back, hidden, testId }: { children: React.ReactNode; label: string; back?: boolean; hidden: boolean; testId: string }) {
  return (
    <span
      data-testid={testId} aria-hidden={hidden}
      className="absolute inset-0 flex flex-col justify-center rounded-lg border border-border bg-black/30 p-4 shadow-lg"
      style={{ backfaceVisibility: "hidden", WebkitBackfaceVisibility: "hidden", transform: back ? "rotateY(180deg)" : undefined }}
    >
      <span className="mb-1 text-2xs uppercase tracking-wide text-text-muted">{label}</span>
      {children}
    </span>
  );
}

const KEYFRAMES = "@keyframes studio-in{from{opacity:0;transform:rotateX(-14deg) translateY(-6px)}to{opacity:1;transform:none}}@media (prefers-reduced-motion:reduce){[data-testid=quiz-card]{animation:none!important}}";

export type { GenResult };
