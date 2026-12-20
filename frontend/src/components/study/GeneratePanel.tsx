"use client";

import React, { useEffect, useMemo, useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { Button, Input, Select } from "@/components/ui/primitives";
import { useKnowledgeStore } from "@/store/knowledge";
import {
  apiGenEstimate, apiGenerate, buildGenRequest, knowledgeErrorMessage, sourceOptionLabel, validateGenRequest,
  type Difficulty, type GenEstimate, type GenKind,
} from "@/lib/knowledge";
import GenResultView from "./GenResultView";

/** Genera quiz o flashcard dalla fonte (o da un argomento) del grafo: stima, consenso, risultato. */
export default function GeneratePanel() {
  const sources = useKnowledgeStore((s) => s.sources);
  const result = useKnowledgeStore((s) => s.result);
  const setResult = useKnowledgeStore((s) => s.setResult);
  const [kind, setKind] = useState<GenKind>("quiz");
  const [by, setBy] = useState<"source" | "topic">("source");
  const [sourceId, setSourceId] = useState("");
  const [topic, setTopic] = useState("");
  const [count, setCount] = useState("8");
  const [difficulty, setDifficulty] = useState<Difficulty>("media");
  const [language, setLanguage] = useState("italiano");
  const [estimate, setEstimate] = useState<GenEstimate | null>(null);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState<"estimate" | "generate" | null>(null);
  const [error, setError] = useState("");

  const ready = useMemo(() => sources.filter((s) => s.status === "ready" && s.has_graph), [sources]);
  useEffect(() => {
    if (!sourceId && ready.length > 0) setSourceId(ready[0].id);
  }, [ready, sourceId]);

  const input = { sourceId: by === "source" ? sourceId : "", topic: by === "topic" ? topic : "", count: Number(count) };
  const problem = validateGenRequest(input);
  const body = () => buildGenRequest({ ...input, difficulty, language });
  const invalidate = () => {
    setEstimate(null);
    setConsent(false);
    setError("");
  };

  const runEstimate = async () => {
    if (problem) return;
    setBusy("estimate");
    setError("");
    try {
      setEstimate(await apiGenEstimate(kind, body()));
      setConsent(false);
    } catch (err) {
      setEstimate(null);
      setError(knowledgeErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const generate = async () => {
    if (!estimate || !consent || problem) return;
    setBusy("generate");
    setError("");
    try {
      const data = await apiGenerate(kind, body(), estimate.max_calls);
      setResult({ kind, data });
    } catch (err) {
      setError(knowledgeErrorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <Select label="Cosa generare" value={kind} onChange={(e) => { setKind(e.target.value as GenKind); invalidate(); }}>
          <option value="quiz">Quiz a scelta multipla</option>
          <option value="flashcards">Flashcard</option>
        </Select>
        <Select label="Materiale da" value={by} onChange={(e) => { setBy(e.target.value as "source" | "topic"); invalidate(); }}>
          <option value="source">Una fonte (solo quella)</option>
          <option value="topic">Un argomento (in tutto il grafo)</option>
        </Select>
        {by === "source" ? (
          <Select label="Fonte" value={sourceId} onChange={(e) => { setSourceId(e.target.value); invalidate(); }}>
            {ready.length === 0 && <option value="">Nessuna fonte pronta</option>}
            {ready.map((s) => <option key={s.id} value={s.id}>{sourceOptionLabel(s)}</option>)}
          </Select>
        ) : (
          <Input label="Argomento" placeholder="es. Teorema di Pitagora" value={topic} onChange={(e) => { setTopic(e.target.value); invalidate(); }} />
        )}
        <Input label="Quanti elementi (1–20)" inputMode="numeric" value={count} onChange={(e) => { setCount(e.target.value); invalidate(); }} />
        <Select label="Difficoltà" value={difficulty} onChange={(e) => { setDifficulty(e.target.value as Difficulty); invalidate(); }}>
          <option value="facile">Facile</option>
          <option value="media">Media</option>
          <option value="difficile">Difficile</option>
        </Select>
        <Input label="Lingua" value={language} onChange={(e) => { setLanguage(e.target.value); invalidate(); }} />
      </div>

      {problem && (by === "topic" ? topic.length > 0 : true) && ready.length > 0 && <p className="text-xs text-text-muted">{problem}</p>}

      <Button variant="outline" size="sm" onClick={runEstimate} disabled={!!problem || busy !== null}>
        {busy === "estimate" && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
        Stima il costo
      </Button>

      {estimate && (
        <div className="space-y-3 rounded-lg border border-border bg-surface-overlay p-3 text-xs" aria-live="polite">
          <p className="font-medium text-text-primary">
            {estimate.calls_typical} richiesta (al massimo {estimate.max_calls}) · ~{estimate.tokens_in_estimate.toLocaleString("it-IT")} token in · ~{estimate.tokens_out_estimate.toLocaleString("it-IT")} token out · modello {estimate.model}
          </p>
          <p className="text-text-secondary">{estimate.pieces} brani di materiale, {estimate.material_chars.toLocaleString("it-IT")} caratteri.</p>
          {estimate.tainted && (
            <p className="flex items-start gap-2 text-status-warn"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" aria-hidden />Il materiale contiene frasi che sembrano istruzioni: il risultato è solo testo da leggere, controllalo.</p>
          )}
          <p className="text-text-muted">Il materiale va al modello cloud di OmniRoute.</p>
          <label className="flex items-start gap-2 text-text-primary">
            <input type="checkbox" className="mt-0.5" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
            <span>Acconsento a questa spesa (fino a {estimate.max_calls} richieste)</span>
          </label>
          <Button size="sm" onClick={generate} disabled={!consent || busy !== null}>
            {busy === "generate" && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
            Genera
          </Button>
        </div>
      )}

      {error && <p role="alert" className="text-xs text-status-error">{error}</p>}
      {result && <GenResultView result={result.data} />}
    </div>
  );
}
