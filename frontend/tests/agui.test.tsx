import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
  actionOutput, applyAguiEvent, explanationOf, argsSummary, currentPhase, detectStruggle, errorMessage, finalText, liveText, pendingApprovals,
  phaseLabel, runProblem, terminalOutput, toolLabel, type AguiEvent, type RunState,
} from "@/lib/agui";
import { createSseParser } from "@/lib/sse";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

// --------------------------------------------------------------------------------------------- helpers
let seq = 0;
const ev = (event: string, extra: Record<string, unknown> = {}): AguiEvent => ({ event, run_id: "r1", chat_id: "c1", seq: ++seq, ts: "t", ...extra });
const started = () => ev("run_started", { model: "m", max_steps: 8, tools: ["terminal_run", "filesystem_read"] });
const proposed = (id: string, extra: Record<string, unknown> = {}) =>
  ev("action_proposed", { action_id: id, step: 1, tool: "terminal_run", category: "terminal", arguments: { command: `echo ${id}` }, may_require_approval: false, ...extra });
const APPROVAL = (status = "pending") => ({
  id: "ap1", tool: "terminal_run", summary: "Eseguire: rm -rf build", reasons: ["Hai letto contenuto esterno"], details: { command: "rm -rf build" },
  actor: "u", chat_id: "c1", status, created_at: "2026-10-01T10:00:00", expires_at: null, decided_by: null, decided_at: null, note: null,
});

function play(events: AguiEvent[]): RunState {
  let state: RunState | null = null;
  for (const e of events) state = applyAguiEvent(state, e);
  return state as RunState;
}
const act1 = (state: RunState, id: string) => state.actions.find((a) => a.id === id)!;

beforeEach(() => { seq = 0; });

// ======================================================================================== reducer: base
describe("applyAguiEvent: apertura e filtri", () => {
  it("run_started apre l'esecuzione con modello, passi massimi e strumenti", () => {
    const s = play([started()]);
    expect(s).toMatchObject({ runId: "r1", chatId: "c1", model: "m", maxSteps: 8, tools: ["terminal_run", "filesystem_read"], status: "running", steps: [], actions: [] });
  });

  it("senza run_started gli altri eventi non creano nulla", () => {
    expect(applyAguiEvent(null, ev("reasoning_delta", { step: 1, content: "x" }))).toBeNull();
  });

  it("evento di un'altra esecuzione (run_id diverso): ignorato", () => {
    const s0 = play([started()]);
    const s1 = applyAguiEvent(s0, { ...ev("reasoning_delta", { step: 1, content: "x" }), run_id: "altro" });
    expect(s1).toBe(s0);
  });

  it("evento duplicato o in ritardo (seq già visto): ignorato", () => {
    const st = started();
    const first = ev("text_delta", { step: 1, content: "ciao" });
    const s = play([st, first]);
    expect(applyAguiEvent(s, first)).toBe(s);
    expect(s.steps[0].text).toBe("ciao");
    const old = { ...ev("text_delta", { step: 1, content: "VECCHIO" }), seq: 1 };
    expect(applyAguiEvent(s, old)).toBe(s);
  });

  it("un nuovo run_started sostituisce l'esecuzione precedente", () => {
    const s = play([started(), proposed("a1")]);
    const next = applyAguiEvent(s, { ...started(), run_id: "r2" })!;
    expect(next.runId).toBe("r2");
    expect(next.actions).toEqual([]);
  });

  it("non muta lo stato in ingresso", () => {
    const s0 = play([started()]);
    const frozen = JSON.stringify(s0);
    Object.freeze(s0.steps);
    Object.freeze(s0.actions);
    applyAguiEvent(s0, ev("text_delta", { step: 1, content: "x" }));
    applyAguiEvent(s0, proposed("a1"));
    expect(JSON.stringify(s0)).toBe(frozen);
  });

  it("evento sconosciuto: stato invariato", () => {
    const s = play([started()]);
    const next = applyAguiEvent(s, ev("qualcosa_di_nuovo"))!;
    expect({ ...next, lastSeq: 0 }).toEqual({ ...s, lastSeq: 0 });
  });
});

describe("applyAguiEvent: testo e ragionamento", () => {
  it("reasoning_delta si accumula per passo; reasoning canonico lo sostituisce", () => {
    let s = play([started(), ev("reasoning_delta", { step: 1, content: "Pen" }), ev("reasoning_delta", { step: 1, content: "so" }), ev("reasoning_delta", { step: 2, content: "B" })]);
    expect(s.steps.map((x) => [x.step, x.reasoning])).toEqual([[1, "Penso"], [2, "B"]]);
    s = applyAguiEvent(s, ev("reasoning", { step: 1, content: "Definitivo" }))!;
    expect(s.steps[0].reasoning).toBe("Definitivo");
  });

  it("text_delta si accumula, text_reset lo svuota", () => {
    let s = play([started(), ev("text_delta", { step: 1, content: "Ci" }), ev("text_delta", { step: 1, content: "ao" })]);
    expect(s.steps[0].text).toBe("Ciao");
    s = applyAguiEvent(s, ev("text_reset", { step: 1 }))!;
    expect(s.steps[0].text).toBe("");
  });

  it("thought e message sostituiscono il testo provvisorio", () => {
    let s = play([started(), ev("text_delta", { step: 1, content: "<tool_call" }), ev("thought", { step: 1, content: "Devo leggere il file" })]);
    expect(s.steps[0]).toMatchObject({ thought: "Devo leggere il file", text: "" });
    s = play([started(), ev("text_delta", { step: 2, content: "Ris" }), ev("message", { step: 2, content: "Risposta finale" })]);
    expect(s.steps[0]).toMatchObject({ message: "Risposta finale", text: "" });
  });

  it("i passi restano ordinati anche se arrivano fuori ordine", () => {
    const s = play([started(), ev("text_delta", { step: 3, content: "c" }), ev("text_delta", { step: 1, content: "a" })]);
    expect(s.steps.map((x) => x.step)).toEqual([1, 3]);
  });
});

// =================================================================================== reducer: azioni
describe("applyAguiEvent: ciclo di vita delle azioni", () => {
  it("proposta → in esecuzione → riuscita, con durata, audit e risultato", () => {
    const result = { stdout: "ok\n", stderr: "", exit_code: 0 };
    let s = play([started(), proposed("a1")]);
    expect(act1(s, "a1")).toMatchObject({ status: "proposed", tool: "terminal_run", category: "terminal", arguments: { command: "echo a1" }, mayRequireApproval: false });
    s = applyAguiEvent(s, ev("action_running", { action_id: "a1" }))!;
    expect(act1(s, "a1").status).toBe("running");
    s = applyAguiEvent(s, ev("action_success", { action_id: "a1", duration_ms: 120, audit_id: "au1", result }))!;
    expect(act1(s, "a1")).toMatchObject({ status: "success", durationMs: 120, auditId: "au1", result });
  });

  it("fallita: salva codice, messaggio, recuperabilità e output", () => {
    const result = { stdout: "", stderr: "Traceback", exit_code: 1 };
    const s = play([started(), proposed("a1"), ev("action_running", { action_id: "a1" }),
      ev("action_failed", { action_id: "a1", code: "exit_nonzero", message: "uscito con 1", recoverable: true, duration_ms: 50, audit_id: "au2", result })]);
    expect(act1(s, "a1")).toMatchObject({ status: "failed", durationMs: 50, result, error: { code: "exit_nonzero", message: "uscito con 1", recoverable: true } });
  });

  it("la stessa azione proposta due volte non si duplica", () => {
    const s = play([started(), proposed("a1"), proposed("a1")]);
    expect(s.actions).toHaveLength(1);
  });

  it("eventi per un'azione mai proposta: ignorati", () => {
    const s0 = play([started()]);
    const s = applyAguiEvent(s0, ev("action_running", { action_id: "fantasma" }))!;
    expect(s.actions).toEqual([]);
  });

  it("un action_running in ritardo non riapre un'azione già conclusa", () => {
    const s0 = play([started(), proposed("a1"), ev("action_success", { action_id: "a1", duration_ms: 1 })]);
    const s = applyAguiEvent(s0, ev("action_running", { action_id: "a1" }))!;
    expect(act1(s, "a1").status).toBe("success");
  });

  it("richiesta di approvazione: l'azione aspetta e porta con sé i dettagli", () => {
    const s = play([started(), proposed("a1", { may_require_approval: true }), ev("human_approval_required", { action_id: "a1", approval: APPROVAL() })]);
    expect(act1(s, "a1").status).toBe("awaiting_approval");
    expect(act1(s, "a1").approval).toMatchObject({ id: "ap1", summary: "Eseguire: rm -rf build", reasons: ["Hai letto contenuto esterno"], details: { command: "rm -rf build" }, status: "pending" });
    expect(pendingApprovals(s).map((a) => a.id)).toEqual(["a1"]);
  });

  it("approvata → l'azione torna in esecuzione e non è più «da decidere»", () => {
    const s = play([started(), proposed("a1"), ev("human_approval_required", { action_id: "a1", approval: APPROVAL() }),
      ev("approval_resolved", { action_id: "a1", approval: APPROVAL("approved") })]);
    expect(act1(s, "a1").status).toBe("running");
    expect(pendingApprovals(s)).toEqual([]);
  });

  it.each(["rejected", "expired", "cancelled"] as const)("approvazione %s → l'azione assume lo stesso stato", (st) => {
    const s = play([started(), proposed("a1"), ev("human_approval_required", { action_id: "a1", approval: APPROVAL() }),
      ev("approval_resolved", { action_id: "a1", approval: APPROVAL(st) })]);
    expect(act1(s, "a1").status).toBe(st);
    expect(act1(s, "a1").approval?.status).toBe(st);
  });

  it("dopo un rifiuto, l'action_failed del backend non cancella lo stato «rifiutata» ma ne conserva l'errore", () => {
    const s = play([started(), proposed("a1"), ev("human_approval_required", { action_id: "a1", approval: APPROVAL() }),
      ev("approval_resolved", { action_id: "a1", approval: APPROVAL("rejected") }),
      ev("action_failed", { action_id: "a1", code: "approval_rejected", message: "Rifiutata", recoverable: true })]);
    expect(act1(s, "a1").status).toBe("rejected");
    expect(act1(s, "a1").error?.code).toBe("approval_rejected");
  });

  it("un action_success dopo un rifiuto non trasforma l'azione in «riuscita»", () => {
    const s = play([started(), proposed("a1"), ev("approval_resolved", { action_id: "a1", approval: APPROVAL("rejected") }), ev("action_success", { action_id: "a1" })]);
    expect(act1(s, "a1").status).toBe("rejected");
  });

  it("una richiesta di approvazione tardiva non riapre un'azione già conclusa", () => {
    const s = play([started(), proposed("a1"), ev("action_success", { action_id: "a1" }), ev("human_approval_required", { action_id: "a1", approval: APPROVAL() })]);
    expect(act1(s, "a1").status).toBe("success");
    expect(pendingApprovals(s)).toEqual([]);
  });

  it("approval_resolved con approvazione non valida (senza id) non cambia lo stato", () => {
    const s = play([started(), proposed("a1"), ev("human_approval_required", { action_id: "a1", approval: APPROVAL() }), ev("approval_resolved", { action_id: "a1", approval: {} })]);
    expect(act1(s, "a1").status).toBe("awaiting_approval");
  });
});

describe("applyAguiEvent: avvisi, errori, fine", () => {
  it("warning e run_error si registrano", () => {
    const s = play([started(), ev("warning", { code: "w1", message: "attenzione" }), ev("run_error", { code: "llm_timeout", message: "lento" })]);
    expect(s.warnings).toEqual([{ code: "w1", message: "attenzione" }]);
    expect(s.error).toEqual({ code: "llm_timeout", message: "lento" });
  });

  it("run_finished chiude l'esecuzione e annulla le azioni rimaste a metà", () => {
    const s = play([started(), proposed("a1"), proposed("a2"), proposed("a3"), ev("action_success", { action_id: "a1" }), ev("action_running", { action_id: "a2" }),
      ev("run_finished", { status: "stopped", steps: 2, tool_calls: 2, duration_ms: 3400 })]);
    expect(s.status).toBe("stopped");
    expect(s.finish).toEqual({ status: "stopped", steps: 2, toolCalls: 2, durationMs: 3400 });
    expect(s.actions.map((a) => a.status)).toEqual(["success", "cancelled", "cancelled"]);
  });

  it("run_finished con stato sconosciuto vale «failed»", () => {
    expect(play([started(), ev("run_finished", { status: "boh" })]).status).toBe("failed");
  });
});

// ================================================================================== derivati per la UI
describe("fase, etichetta, testo", () => {
  it("fasi: nessuna esecuzione, ragionamento, scrittura, strumento, attesa, fine", () => {
    expect(currentPhase(null)).toBe("starting");
    const base = [started()];
    expect(currentPhase(play(base))).toBe("starting");
    expect(currentPhase(play([...base, ev("reasoning_delta", { step: 1, content: "x" })]))).toBe("reasoning");
    expect(currentPhase(play([...base, ev("reasoning_delta", { step: 1, content: "x" }), ev("text_delta", { step: 1, content: "t" })]))).toBe("writing");
    expect(currentPhase(play([...base, proposed("a1"), ev("action_running", { action_id: "a1" })]))).toBe("running_tool");
    expect(currentPhase(play([...base, proposed("a1"), ev("human_approval_required", { action_id: "a1", approval: APPROVAL() })]))).toBe("awaiting_approval");
    expect(currentPhase(play([...base, ev("run_finished", { status: "completed" })]))).toBe("finished");
  });

  it("l'attesa di approvazione ha la precedenza sull'esecuzione di un altro strumento", () => {
    const s = play([started(), proposed("a1"), proposed("a2"), ev("action_running", { action_id: "a1" }), ev("human_approval_required", { action_id: "a2", approval: APPROVAL() })]);
    expect(currentPhase(s)).toBe("awaiting_approval");
  });

  it("etichette in italiano, con il nome dello strumento in esecuzione", () => {
    const s = play([started(), proposed("a1", { tool: "terminal_run" }), ev("action_running", { action_id: "a1" })]);
    expect(phaseLabel(s)).toBe("Eseguo terminal run");
    expect(phaseLabel(play([started(), proposed("a1", { tool: "terminal.run_script" }), ev("action_running", { action_id: "a1" })]))).toBe("Eseguo terminal run script");
    expect(phaseLabel(null)).toBe("Mi preparo");
    expect(phaseLabel(play([started(), ev("run_finished", { status: "completed" })]))).toBe("Completato");
  });

  it("toolLabel toglie il prefisso di categoria e i separatori", () => {
    expect(toolLabel("filesystem_read_file")).toBe("filesystem read file");
    expect(toolLabel("omniroute_web_search")).toBe("omniroute web search");
    expect(toolLabel("terminal")).toBe("terminal");
  });

  it("finalText: l'ultimo message canonico; altrimenti il testo provvisorio; mai il testo di un passo con tool_call", () => {
    expect(finalText(null)).toBe("");
    expect(finalText(play([started(), ev("message", { step: 1, content: "Uno" }), ev("message", { step: 2, content: "Due" })]))).toBe("Due");
    expect(finalText(play([started(), ev("text_delta", { step: 1, content: "parziale" })]))).toBe("parziale");
    expect(finalText(play([started(), ev("text_delta", { step: 1, content: "<tool_call>{" }), ev("thought", { step: 1, content: "penso" })]))).toBe("");
  });

  it("liveText: solo durante l'esecuzione e prima del message canonico", () => {
    expect(liveText(play([started(), ev("text_delta", { step: 1, content: "Ci" })]))).toBe("Ci");
    expect(liveText(play([started(), ev("text_delta", { step: 1, content: "Ci" }), ev("message", { step: 1, content: "Ciao" })]))).toBe("");
    expect(liveText(play([started(), ev("text_delta", { step: 1, content: "Ci" }), ev("run_finished", { status: "completed" })]))).toBe("");
    expect(liveText(null)).toBe("");
  });
});

// ============================================================================== loop di correzione
describe("detectStruggle / runProblem", () => {
  const fail = (id: string, args: Record<string, unknown> = { command: `x${id}` }) => [
    proposed(id, { arguments: args }), ev("action_running", { action_id: id }),
    ev("action_failed", { action_id: id, code: "exit_nonzero", message: "m", recoverable: true }),
  ];
  const ok = (id: string, args: Record<string, unknown> = { command: `y${id}` }) => [
    proposed(id, { arguments: args }), ev("action_success", { action_id: id }),
  ];

  it("nessun fallimento: nessun problema", () => {
    expect(detectStruggle(play([started(), ...ok("a")]))).toEqual({ level: "none", consecutiveFailures: 0, repeatedCalls: 0 });
    expect(detectStruggle(null).level).toBe("none");
  });

  it("un solo fallimento: ancora nessun avviso", () => {
    expect(detectStruggle(play([started(), ...fail("a")])).level).toBe("none");
  });

  it("due fallimenti di fila: «si sta correggendo» (avviso, non errore)", () => {
    const s = play([started(), ...fail("a"), ...fail("b")]);
    expect(detectStruggle(s)).toMatchObject({ level: "correcting", consecutiveFailures: 2 });
    expect(runProblem(s)).toBeNull();
  });

  it("tre fallimenti di fila: loop, con riquadro rosso", () => {
    const s = play([started(), ...fail("a"), ...fail("b"), ...fail("c")]);
    expect(detectStruggle(s)).toMatchObject({ level: "loop", consecutiveFailures: 3 });
    expect(runProblem(s)).toMatchObject({ kind: "loop", title: "Loop di correzione" });
  });

  it("un successo azzera i fallimenti consecutivi", () => {
    const s = play([started(), ...fail("a"), ...fail("b"), ...ok("c"), ...fail("d")]);
    expect(detectStruggle(s)).toMatchObject({ level: "none", consecutiveFailures: 1 });
  });

  it("un rifiuto dell'utente non conta come errore dell'agente e non azzera la serie", () => {
    const rejected = () => [proposed("r"), ev("approval_resolved", { action_id: "r", approval: APPROVAL("rejected") })];
    const s = play([started(), ...fail("a"), ...rejected(), ...fail("b")]);
    expect(s.actions.map((x) => x.status)).toEqual(["failed", "rejected", "failed"]);
    expect(detectStruggle(s)).toMatchObject({ level: "correcting", consecutiveFailures: 2 });
    const onlyRejected = play([started(), ...rejected()]);
    expect(detectStruggle(onlyRejected).consecutiveFailures).toBe(0);
  });

  it("la stessa chiamata fallita 3 volte è loop anche se intervallata da successi (ordine delle chiavi irrilevante)", () => {
    const s = play([started(), ...fail("a", { a: 1, b: 2 }), ...ok("o1"), ...fail("b", { b: 2, a: 1 }), ...ok("o2"), ...fail("c", { a: 1, b: 2 })]);
    expect(detectStruggle(s)).toMatchObject({ level: "loop", consecutiveFailures: 1, repeatedCalls: 3 });
  });

  it("la stessa chiamata fallita solo 2 volte (con un successo in mezzo) non è loop", () => {
    const s = play([started(), ...fail("a", { a: 1 }), ...ok("o1"), ...fail("b", { a: 1 })]);
    expect(detectStruggle(s)).toMatchObject({ level: "none", repeatedCalls: 2 });
  });

  it("chiamate diverse (stesso tool, argomenti diversi) non contano come ripetute", () => {
    const s = play([started(), ...fail("a", { command: "uno" }), ...ok("o"), ...fail("b", { command: "due" }), ...ok("p"), ...fail("c", { command: "tre" })]);
    expect(detectStruggle(s).repeatedCalls).toBe(1);
  });

  it("codice repeated_call dal backend → loop", () => {
    const s = play([started(), proposed("a"), ev("action_failed", { action_id: "a", code: "repeated_call", message: "ripetuta", recoverable: true })]);
    expect(detectStruggle(s).level).toBe("loop");
  });

  it("run_error loop_detected → riquadro rosso «Loop di correzione» con il testo italiano", () => {
    const s = play([started(), ev("run_error", { code: "loop_detected", message: "english" })]);
    expect(runProblem(s)).toEqual({ kind: "loop", title: "Loop di correzione", message: errorMessage("loop_detected", ""), code: "loop_detected", detail: "english" });
    expect(runProblem(s)!.message).toContain("ripetere la stessa chiamata");
  });

  it("run_error generico → «Errore dell'agente»; codice sconosciuto usa il testo del backend", () => {
    expect(runProblem(play([started(), ev("run_error", { code: "omniroute_timeout", message: "x" })]))).toMatchObject({ kind: "error", title: "Errore dell'agente", message: "OmniRoute non ha risposto in tempo." });
    expect(runProblem(play([started(), ev("run_error", { code: "mai_visto", message: "Testo del backend" })]))!.message).toBe("Testo del backend");
  });

  it("passi esauriti → riquadro con titolo dedicato; esecuzione fallita senza dettagli → riquadro generico", () => {
    expect(runProblem(play([started(), ev("run_finished", { status: "max_steps" })]))).toMatchObject({ kind: "max_steps", title: "Passi esauriti" });
    expect(runProblem(play([started(), ev("run_finished", { status: "failed" })]))).toMatchObject({ kind: "error", title: "Esecuzione fallita" });
  });

  it("esecuzione fermata dall'utente: nessun riquadro (anche con azioni annullate); completata senza problemi: nessun riquadro", () => {
    expect(runProblem(play([started(), ...fail("a"), ev("run_finished", { status: "stopped" })]))).toBeNull();
    const stoppedAfterLoop = play([started(), ...fail("a"), ...fail("b"), ...fail("c"), ev("run_finished", { status: "stopped" })]);
    expect(detectStruggle(stoppedAfterLoop).level).toBe("loop");
    expect(runProblem(stoppedAfterLoop)).toBeNull();
    expect(runProblem(play([started(), ...ok("a"), ev("run_finished", { status: "completed" })]))).toBeNull();
    expect(runProblem(null)).toBeNull();
  });

  it("loop con messaggio sul numero di errori di fila", () => {
    const s = play([started(), ...fail("a"), ...fail("b"), ...fail("c"), ...fail("d")]);
    expect(runProblem(s)!.message).toContain("4 azioni di fila");
  });
});

describe("helper sul risultato", () => {
  it("terminalOutput: estrae stdout/stderr/exit code; null se non è un risultato da terminale", () => {
    expect(terminalOutput({ stdout: "a", stderr: "b", exit_code: 2, timed_out: true, stdout_truncated: true, stderr_truncated: false }))
      .toEqual({ stdout: "a", stderr: "b", exitCode: 2, timedOut: true, stdoutTruncated: true, stderrTruncated: false });
    expect(terminalOutput({ stdout: "solo" })).toMatchObject({ stdout: "solo", stderr: "", exitCode: null });
    expect(terminalOutput({ content: "file" })).toBeNull();
    expect(terminalOutput(null)).toBeNull();
    expect(terminalOutput("testo")).toBeNull();
  });

  it("argsSummary: sceglie il campo più significativo, comprime gli spazi e tronca", () => {
    expect(argsSummary({ command: "ls   -la\n/tmp", cwd: "/x" })).toBe("ls -la /tmp");
    expect(argsSummary({ path: "/projects/a.txt" })).toBe("/projects/a.txt");
    expect(argsSummary({ n: 3 })).toBe('{"n":3}');
    const long = argsSummary({ command: "x".repeat(300) }, 20);
    expect(long).toHaveLength(20);
    expect(long.endsWith("…")).toBe(true);
  });
});

// ======================================================================================= parser SSE
describe("createSseParser", () => {
  const collect = () => {
    const out: string[] = [];
    return { out, p: createSseParser((d) => out.push(d)) };
  };

  it("righe complete, anche più eventi in un solo pezzo", () => {
    const { out, p } = collect();
    p.push('data: {"a":1}\n\ndata: {"b":2}\n\n');
    expect(out).toEqual(['{"a":1}', '{"b":2}']);
  });

  it("evento spezzato a metà riga fra due pezzi", () => {
    const { out, p } = collect();
    p.push('data: {"event":"te');
    expect(out).toEqual([]);
    p.push('xt_delta"}\n\n');
    expect(out).toEqual(['{"event":"text_delta"}']);
  });

  it("ignora commenti keepalive e altri campi; accetta CRLF e «data:» senza spazio", () => {
    const { out, p } = collect();
    p.push(": keepalive\r\nevent: x\r\ndata:{\"a\":1}\r\n\r\n: ancora\n");
    expect(out).toEqual(['{"a":1}']);
  });

  it("[DONE] passa come testo; flush recupera una riga finale senza newline", () => {
    const { out, p } = collect();
    p.push("data: [DONE]\n\ndata: ultimo");
    expect(out).toEqual(["[DONE]"]);
    p.flush();
    expect(out).toEqual(["[DONE]", "ultimo"]);
    p.flush();
    expect(out).toEqual(["[DONE]", "ultimo"]);
  });
});

// ============================================================ rete finta, store, componenti, hook
type Reply = { status?: number; body?: unknown; sse?: (object | "[DONE]")[]; delay?: number; chunks?: string[] };
type Handler = (init?: RequestInit) => Reply | Promise<Reply>;
let routes: Record<string, Handler>;
let calls: { key: string; init?: RequestInit }[];
const enc = new TextEncoder();

function mockFetch() {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${String(url).replace("http://localhost:8000", "")}`;
    calls.push({ key, init });
    const handler = routes[key];
    const reply: Reply = handler ? await handler(init) : { status: 200, body: [] };
    if (reply.delay) await new Promise((r) => setTimeout(r, reply.delay));
    const status = reply.status ?? 200;
    const pieces = reply.chunks ?? (reply.sse ? [reply.sse.map((e) => `data: ${e === "[DONE]" ? e : JSON.stringify(e)}\n\n`).join("")] : undefined);
    const body = pieces
      ? new ReadableStream<Uint8Array>({ start(c) { for (const p of pieces) c.enqueue(enc.encode(p)); c.close(); } })
      : undefined;
    return { ok: status < 400, status, statusText: "x", json: async () => reply.body ?? {}, body } as any;
  }));
}
const tick = (ms = 60) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
const callsTo = (key: string) => calls.filter((c) => c.key === key);
const bodyOf = (c: { init?: RequestInit }) => JSON.parse(c.init!.body as string);

let root: Root | null = null;
let host: HTMLDivElement | null = null;
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}
const click = (el: Element) => act(async () => { el.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
const q = (sel: string, scope: ParentNode = document) => scope.querySelector(sel) as HTMLElement | null;
const qa = (sel: string, scope: ParentNode = document) => Array.from(scope.querySelectorAll(sel)) as HTMLElement[];

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
  routes = {};
  mockFetch();
  window.scrollTo = vi.fn() as any;
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

async function freshStores(extra: Record<string, unknown> = {}) {
  localStorage.setItem("jarvis-store", JSON.stringify({ state: { token: "t", username: "u", settings: { omnirouteUrl: "", omnirouteApiKey: "", systemPrompt: "sp", selectedModel: "auto", onboardingCompleted: true }, activeChatId: null, ...extra }, version: 0 }));
  const main = (await import("@/store")).useJarvisStore;
  const agent = (await import("@/store/agent")).useAgentStore;
  return { main, agent };
}

// ----------------------------------------------------------------------------- apiStreamAuto
describe("apiStreamAuto", () => {
  async function run(reply: Reply, signal = new AbortController().signal) {
    routes["POST /chat/auto"] = () => reply;
    const { apiStreamAuto } = await import("@/lib/api");
    const events: any[] = [];
    const log: string[] = [];
    await new Promise<void>((resolve) => {
      apiStreamAuto({ message: "ciao" }, "tok", (e) => events.push(e), () => { log.push("done"); resolve(); }, (e) => { log.push(`err:${e.message}`); resolve(); }, signal);
    });
    await new Promise((r) => setTimeout(r, 20));
    return { events, log };
  }

  it("manda il token e il corpo; consegna ogni evento JSON; onDone una volta sola", async () => {
    const { events, log } = await run({ sse: [{ event: "route_decided", stream: "agui" }, { choices: [{ delta: { content: "a" } }] }, "[DONE]"] });
    expect(events).toEqual([{ event: "route_decided", stream: "agui" }, { choices: [{ delta: { content: "a" } }] }]);
    expect(log).toEqual(["done"]);
    const c = callsTo("POST /chat/auto")[0];
    expect((c.init!.headers as Record<string, string>).Authorization).toBe("Bearer tok");
    expect(bodyOf(c)).toEqual({ message: "ciao" });
  });

  it("senza [DONE]: la chiusura del flusso chiama comunque onDone, una volta sola", async () => {
    const { events, log } = await run({ sse: [{ event: "run_started" }] });
    expect(events).toHaveLength(1);
    expect(log).toEqual(["done"]);
  });

  it("eventi spezzati fra più pezzi di rete arrivano interi; keepalive e righe non-JSON ignorati", async () => {
    const { events } = await run({ chunks: [": keepalive\n\ndata: {\"event\":\"text_", "delta\",\"content\":\"ciao\"}\n\ndata: non-json\n\n", "data: [DONE]\n\n"] });
    expect(events).toEqual([{ event: "text_delta", content: "ciao" }]);
  });

  it("dopo [DONE] gli eventi successivi si ignorano", async () => {
    const { events } = await run({ sse: ["[DONE]", { event: "tardivo" }] });
    expect(events).toEqual([]);
  });

  it("errore HTTP: onError col testo del backend (detail di FastAPI), mai onDone", async () => {
    const { log } = await run({ status: 409, body: { detail: "Un'esecuzione è già in corso" } });
    expect(log).toEqual(["err:Un'esecuzione è già in corso"]);
  });

  it("interruzione volontaria (abort) = chiusura normale, non errore", async () => {
    const ctl = new AbortController();
    ctl.abort();
    vi.stubGlobal("fetch", vi.fn(async () => { const e = new Error("abort"); e.name = "AbortError"; throw e; }));
    const { apiStreamAuto } = await import("@/lib/api");
    const log: string[] = [];
    await new Promise<void>((resolve) => apiStreamAuto({ message: "x" }, "t", () => {}, () => { log.push("done"); resolve(); }, () => { log.push("err"); resolve(); }, ctl.signal));
    expect(log).toEqual(["done"]);
  });

  it("apiDecideApproval e apiAgentStop: rotte e corpo", async () => {
    const api = await import("@/lib/api");
    await api.apiDecideApproval("ap/1", true);
    await api.apiDecideApproval("ap2", false, "no");
    await api.apiAgentStop("c9");
    expect(bodyOf(callsTo("POST /tools/approvals/ap%2F1")[0])).toEqual({ approve: true });
    expect(bodyOf(callsTo("POST /tools/approvals/ap2")[0])).toEqual({ approve: false, note: "no" });
    expect(bodyOf(callsTo("POST /agent/stop")[0])).toEqual({ chat_id: "c9" });
  });
});

// ---------------------------------------------------------------------------------- store agente
describe("store dell'agente", () => {
  it("dispatch applica il reducer; route_decided salva l'instradamento", async () => {
    const { agent } = await freshStores();
    agent.getState().dispatch({ event: "route_decided", route: "agent", stream: "agui", confidence: 0.9, degraded_reason: null });
    expect(agent.getState().route).toEqual({ route: "agent", stream: "agui", confidence: 0.9, degradedReason: null });
    agent.getState().dispatch(started());
    agent.getState().dispatch(proposed("a1"));
    expect(agent.getState().run?.actions).toHaveLength(1);
    agent.getState().begin();
    expect(agent.getState().run).toBeNull();
    expect(agent.getState().route).toBeNull();
  });

  it("decide: invia la decisione ma NON cambia lo stato dell'azione (lo decide solo il backend)", async () => {
    const { agent } = await freshStores();
    routes["POST /tools/approvals/ap1"] = () => ({ body: { status: "approved" } });
    agent.getState().dispatch(started());
    agent.getState().dispatch(proposed("a1"));
    agent.getState().dispatch(ev("human_approval_required", { action_id: "a1", approval: APPROVAL() }));
    await act(async () => { await agent.getState().decide("ap1", true); });
    expect(bodyOf(callsTo("POST /tools/approvals/ap1")[0])).toEqual({ approve: true });
    expect(agent.getState().run!.actions[0].status).toBe("awaiting_approval");
    expect(agent.getState().deciding).toEqual({});
    // lo stato cambia quando arriva l'evento
    agent.getState().dispatch(ev("approval_resolved", { action_id: "a1", approval: APPROVAL("approved") }));
    expect(agent.getState().run!.actions[0].status).toBe("running");
  });

  it("decide: un secondo click mentre la prima richiesta è in volo non invia nulla", async () => {
    const { agent } = await freshStores();
    routes["POST /tools/approvals/ap1"] = () => ({ body: {}, delay: 80 });
    let p1!: Promise<void>;
    await act(async () => { p1 = agent.getState().decide("ap1", true); });
    expect(agent.getState().deciding).toEqual({ ap1: true });
    await act(async () => { await agent.getState().decide("ap1", false); });
    await act(async () => { await p1; });
    expect(callsTo("POST /tools/approvals/ap1")).toHaveLength(1);
    expect(bodyOf(callsTo("POST /tools/approvals/ap1")[0]).approve).toBe(true);
  });

  it("decide: errore del backend → messaggio visibile, pulsanti di nuovo attivi", async () => {
    const { agent } = await freshStores();
    routes["POST /tools/approvals/ap1"] = () => ({ status: 404, body: { detail: "Richiesta non trovata" } });
    await act(async () => { await agent.getState().decide("ap1", true); });
    expect(agent.getState().decisionError).toBe("Richiesta non trovata");
    expect(agent.getState().deciding).toEqual({});
    agent.getState().clearDecisionError();
    expect(agent.getState().decisionError).toBeNull();
  });

  it("markStopped chiude un'esecuzione in corso (azioni a metà annullate) e non tocca una già finita", async () => {
    const { agent } = await freshStores();
    agent.getState().dispatch(started());
    agent.getState().dispatch(proposed("a1"));
    agent.getState().markStopped();
    expect(agent.getState().run).toMatchObject({ status: "stopped" });
    expect(agent.getState().run!.actions[0].status).toBe("cancelled");
    agent.getState().dispatch(started());
    agent.getState().dispatch(ev("run_finished", { status: "completed" }));
    agent.getState().markStopped();
    expect(agent.getState().run!.status).toBe("completed");
  });

  it("failLocally crea un'esecuzione fallita con l'errore (anche se non era mai partita)", async () => {
    const { agent } = await freshStores();
    agent.getState().failLocally("stream_error", "Failed to fetch");
    const run = agent.getState().run!;
    expect(run.status).toBe("failed");
    expect(runProblem(run)).toMatchObject({ kind: "error", message: "Connessione con il backend interrotta.", code: "stream_error" });
  });
});

// ----------------------------------------------------------------------------------- componenti
const RESULT_FAIL = { stdout: "riga uno\n", stderr: "Traceback: boom", exit_code: 1, timed_out: false, stdout_truncated: true, stderr_truncated: false };

describe("ActionCard (accordion stdout/stderr)", () => {
  async function card(events: AguiEvent[], id = "a1") {
    const state = play(events);
    const { default: ActionCard } = await import("@/components/chat/agent/ActionCard");
    await mount(<ActionCard action={state.actions.find((a) => a.id === id)!} />);
  }
  const success = [started(), proposed("a1", { arguments: { command: "echo ciao" } }), ev("action_success", { action_id: "a1", duration_ms: 1500, result: { stdout: "ciao\n", stderr: "", exit_code: 0 } })];

  it("chiusa di default: mostra strumento, comando, stato e durata ma non l'output", async () => {
    await card(success);
    expect(q("[data-testid=action-card]")!.getAttribute("data-status")).toBe("success");
    expect(host!.textContent).toContain("echo ciao");
    expect(host!.textContent).toContain("Riuscita");
    expect(host!.textContent).toContain("1.5 s");
    expect(q("[data-testid=action-body]")).toBeNull();
    expect(q("button")!.getAttribute("aria-expanded")).toBe("false");
  });

  it("si apre al click e mostra stdout, codice di uscita; si richiude al secondo click", async () => {
    await card(success);
    await click(q("button")!);
    expect(q("button")!.getAttribute("aria-expanded")).toBe("true");
    expect(q("[data-testid=action-stdout]")!.textContent).toContain("ciao");
    expect(q("[data-testid=action-stderr]")).toBeNull();
    expect(q("[data-testid=action-exit]")!.textContent).toContain("0");
    await click(q("button")!);
    expect(q("[data-testid=action-body]")).toBeNull();
  });

  it("azione fallita: si apre da sola e mostra stderr, errore, codice di uscita e «troncato»", async () => {
    await card([started(), proposed("a1"), ev("action_failed", { action_id: "a1", code: "exit_nonzero", message: "Lo script è terminato con codice di uscita 1.", recoverable: true, duration_ms: 20, result: RESULT_FAIL })]);
    expect(q("[data-testid=action-body]")).not.toBeNull();
    expect(q("[data-testid=action-stderr]")!.textContent).toContain("Traceback: boom");
    expect(q("[data-testid=action-stderr] pre")!.className).toContain("text-red-300");
    expect(q("[data-testid=action-stdout] pre")!.className).not.toContain("text-red-300");
    expect(q("[data-testid=action-stdout]")!.textContent).toContain("riga uno");
    expect(q("[data-testid=action-stdout]")!.textContent).toContain("troncato");
    expect(q("[data-testid=action-stderr]")!.textContent).not.toContain("troncato");
    expect(q("[data-testid=action-error]")!.textContent).toContain("Lo script è terminato con un errore.");
    expect(q("[data-testid=action-exit]")!.textContent).toContain("1");
    expect(q("[data-testid=action-card]")!.getAttribute("data-status")).toBe("failed");
  });

  it("se l'utente chiude una card fallita, la sua scelta vince", async () => {
    await card([started(), proposed("a1"), ev("action_failed", { action_id: "a1", code: "exit_nonzero", message: "m", recoverable: true, result: RESULT_FAIL })]);
    await click(q("button")!);
    expect(q("[data-testid=action-body]")).toBeNull();
  });

  it("in esecuzione senza output: «in attesa di output»", async () => {
    await card([started(), proposed("a1"), ev("action_running", { action_id: "a1" })]);
    await click(q("button")!);
    expect(q("[data-testid=action-body]")!.textContent).toContain("in attesa di output");
  });

  it("risultato non da terminale: si mostra il contenuto grezzo; output vuoto: «Nessun output»", async () => {
    await card([started(), proposed("a1", { tool: "filesystem_read", arguments: { path: "/p/a.txt" } }), ev("action_success", { action_id: "a1", result: { content: "dentro il file" } })]);
    await click(q("button")!);
    expect(q("[data-testid=action-result]")!.textContent).toContain("dentro il file");
    expect(q("[data-testid=action-stdout]")).toBeNull();
    await act(async () => root!.unmount()); root = null; host!.remove();
    await card([started(), proposed("a1"), ev("action_success", { action_id: "a1", result: { stdout: "", stderr: "", exit_code: 0 } })]);
    await click(q("button")!);
    expect(host!.textContent).toContain("Nessun output");
  });

  it("azione rifiutata: stato «Rifiutata», nessun output", async () => {
    await card([started(), proposed("a1"), ev("approval_resolved", { action_id: "a1", approval: APPROVAL("rejected") })]);
    expect(host!.textContent).toContain("Rifiutata");
    expect(q("[data-testid=action-card]")!.getAttribute("data-status")).toBe("rejected");
  });
});

describe("ApprovalModal (handoff)", () => {
  async function open() {
    const { main, agent } = await freshStores();
    agent.getState().dispatch(started());
    agent.getState().dispatch(proposed("a1", { may_require_approval: true }));
    agent.getState().dispatch(ev("human_approval_required", { action_id: "a1", approval: APPROVAL() }));
    const { default: ApprovalModal } = await import("@/components/chat/agent/ApprovalModal");
    await mount(<ApprovalModal />);
    return { main, agent };
  }
  const bt = (id: string) => q(`[data-testid=${id}]`) as HTMLButtonElement;

  it("senza richieste in attesa non c'è nessun modale", async () => {
    const { agent } = await freshStores();
    agent.getState().dispatch(started());
    const { default: ApprovalModal } = await import("@/components/chat/agent/ApprovalModal");
    await mount(<ApprovalModal />);
    expect(q("[data-testid=approval-modal]")).toBeNull();
  });

  it("mostra riepilogo, motivi e dettagli dell'azione che chiede il permesso", async () => {
    await open();
    expect(q("[data-testid=approval-summary]")!.textContent).toBe("Eseguire: rm -rf build");
    expect(q("[data-testid=approval-reasons]")!.textContent).toContain("Hai letto contenuto esterno");
    expect(q("[data-testid=approval-details]")!.textContent).toContain("rm -rf build");
  });

  it("Approva e Rifiuta mandano la decisione giusta", async () => {
    const { agent } = await open();
    routes["POST /tools/approvals/ap1"] = () => ({ body: {} });
    await click(bt("approval-approve"));
    await tick();
    expect(bodyOf(callsTo("POST /tools/approvals/ap1")[0])).toEqual({ approve: true });
    await click(bt("approval-reject"));
    await tick();
    expect(bodyOf(callsTo("POST /tools/approvals/ap1")[1])).toEqual({ approve: false });
    expect(agent.getState().run!.actions[0].status).toBe("awaiting_approval");
  });

  it("durante l'invio i pulsanti sono disattivati", async () => {
    await open();
    routes["POST /tools/approvals/ap1"] = () => ({ body: {}, delay: 120 });
    await click(bt("approval-approve"));
    expect(bt("approval-approve").disabled).toBe(true);
    expect(bt("approval-reject").disabled).toBe(true);
    await tick(200);
    expect(bt("approval-approve").disabled).toBe(false);
  });

  it("clic fuori dal modale e tasto Esc NON lo chiudono: va deciso", async () => {
    await open();
    const overlay = q("[data-testid=approval-modal]")!.closest(".fixed") as HTMLElement;
    await click(overlay);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await tick();
    expect(q("[data-testid=approval-modal]")).not.toBeNull();
    expect(calls.filter((c) => c.key.startsWith("POST /tools/approvals"))).toHaveLength(0);
  });

  it("errore nell'invio: messaggio visibile nel modale", async () => {
    await open();
    routes["POST /tools/approvals/ap1"] = () => ({ status: 500, body: { detail: "Backend KO" } });
    await click(bt("approval-approve"));
    await tick();
    expect(q("[data-testid=approval-error]")!.textContent).toBe("Backend KO");
  });

  it("quando il backend conferma (approval_resolved) il modale si chiude da solo", async () => {
    const { agent } = await open();
    await act(async () => { agent.getState().dispatch(ev("approval_resolved", { action_id: "a1", approval: APPROVAL("approved") })); });
    await tick(400);
    expect(q("[data-testid=approval-modal]")).toBeNull();
  });

  it("più richieste in attesa: si decide una alla volta e si avvisa delle altre", async () => {
    const { agent } = await open();
    agent.getState().dispatch(proposed("a2"));
    agent.getState().dispatch(ev("human_approval_required", { action_id: "a2", approval: { ...APPROVAL(), id: "ap2", summary: "Seconda" } }));
    await tick();
    expect(q("[data-testid=approval-summary]")!.textContent).toBe("Eseguire: rm -rf build");
    expect(q("[data-testid=approval-modal]")!.textContent).toContain("Altre 1 richieste in attesa");
  });
});

describe("AgentErrorBox / AgentStatus / Orb", () => {
  const fail = (id: string) => [proposed(id), ev("action_failed", { action_id: id, code: "exit_nonzero", message: "m", recoverable: true })];

  it("riquadro rosso con role=alert per loop_detected, con titolo e codice", async () => {
    const { default: Box } = await import("@/components/chat/agent/AgentErrorBox");
    await mount(<Box run={play([started(), ev("run_error", { code: "loop_detected", message: "x" })])} />);
    const box = q("[data-testid=agent-error]")!;
    expect(box.getAttribute("role")).toBe("alert");
    expect(box.getAttribute("data-kind")).toBe("loop");
    expect(box.textContent).toContain("Loop di correzione");
    expect(box.textContent).toContain("loop_detected");
  });

  it("due errori di fila (ancora in esecuzione): banner ambra, non riquadro rosso; con 3 diventa rosso", async () => {
    const { default: Box } = await import("@/components/chat/agent/AgentErrorBox");
    await mount(<Box run={play([started(), ...fail("a"), ...fail("b")])} />);
    expect(q("[data-testid=agent-struggling]")!.textContent).toContain("2 azioni di fila");
    expect(q("[data-testid=agent-error]")).toBeNull();
    await act(async () => { root!.render(<Box run={play([started(), ...fail("a"), ...fail("b"), ...fail("c")])} />); });
    expect(q("[data-testid=agent-struggling]")).toBeNull();
    expect(q("[data-testid=agent-error]")!.getAttribute("data-kind")).toBe("loop");
  });

  it("niente riquadri per un'esecuzione sana o assente", async () => {
    const { default: Box } = await import("@/components/chat/agent/AgentErrorBox");
    await mount(<Box run={play([started(), proposed("a"), ev("action_success", { action_id: "a" })])} />);
    expect(host!.textContent).toBe("");
    await act(async () => { root!.render(<Box run={null} />); });
    expect(host!.textContent).toBe("");
  });

  it("l'Orb cambia colore: ragiona, strumento, attesa approvazione, difficoltà", async () => {
    const { orbTone, default: Status } = await import("@/components/chat/agent/AgentStatus");
    expect(orbTone(play([started(), ev("reasoning_delta", { step: 1, content: "x" })]))).toBe("think");
    expect(orbTone(play([started(), proposed("a"), ev("action_running", { action_id: "a" })]))).toBe("tool");
    expect(orbTone(play([started(), proposed("a"), ev("human_approval_required", { action_id: "a", approval: APPROVAL() })]))).toBe("wait");
    expect(orbTone(play([started(), ...fail("a"), ...fail("b")]))).toBe("error");
    await mount(<Status run={play([started(), proposed("a"), ev("action_running", { action_id: "a" })])} />);
    expect(q("[data-orb-tone]")!.getAttribute("data-orb-tone")).toBe("tool");
    expect(q("[role=status]")!.textContent).toBe("Eseguo terminal run…");
  });

  it("a esecuzione finita l'Orb si ferma (nessun tono attivo) e l'etichetta non ha i puntini", async () => {
    const { default: Status } = await import("@/components/chat/agent/AgentStatus");
    await mount(<Status run={play([started(), ev("run_finished", { status: "completed" })])} />);
    expect(q("[data-orb-tone]")).toBeNull();
    expect(q("[role=status]")!.textContent).toBe("Completato");
  });
});

describe("AgentRunPanel", () => {
  it("in corso: stato + azioni; a fine esecuzione si richiude in un riepilogo che si riapre al click", async () => {
    const { default: Panel } = await import("@/components/chat/agent/AgentRunPanel");
    const running = play([started(), ev("reasoning_delta", { step: 1, content: "penso" }), proposed("a1"), ev("action_success", { action_id: "a1", result: { stdout: "x", stderr: "", exit_code: 0 } })]);
    await mount(<Panel run={running} />);
    expect(q("[data-testid=agent-status]")).not.toBeNull();
    expect(qa("[data-testid=action-card]")).toHaveLength(1);
    expect(q("[data-testid=agent-reasoning]")!.textContent).toContain("penso");

    const finished = play([started(), proposed("a1"), ev("action_success", { action_id: "a1" }), ev("run_finished", { status: "completed", duration_ms: 2500 })]);
    await act(async () => { root!.render(<Panel run={finished} />); });
    expect(q("[data-testid=agent-status]")).toBeNull();
    expect(qa("[data-testid=action-card]")).toHaveLength(0);
    const toggle = q("button[aria-expanded]")!;
    expect(toggle.textContent).toContain("1 azione");
    expect(toggle.textContent).toContain("2.5 s");
    await click(toggle);
    expect(qa("[data-testid=action-card]")).toHaveLength(1);
  });

  it("a fine esecuzione con un problema resta aperto e mostra il riquadro rosso", async () => {
    const { default: Panel } = await import("@/components/chat/agent/AgentRunPanel");
    await mount(<Panel run={play([started(), proposed("a1"), ev("action_failed", { action_id: "a1", code: "exit_nonzero", message: "m", recoverable: true, result: RESULT_FAIL }), ev("run_error", { code: "llm_timeout", message: "x" }), ev("run_finished", { status: "failed" })])} />);
    expect(qa("[data-testid=action-card]")).toHaveLength(1);
    expect(q("[data-testid=agent-error]")!.textContent).toContain("Il modello non ha risposto in tempo.");
  });

  it("nessuna esecuzione: non renderizza nulla", async () => {
    const { default: Panel } = await import("@/components/chat/agent/AgentRunPanel");
    await mount(<Panel run={null} />);
    expect(host!.textContent).toBe("");
  });
});

// ------------------------------------------------------------------------------- useChat + /chat/auto
describe("useChat con /chat/auto", () => {
  async function useChat(extra: Record<string, unknown> = {}) {
    const stores = await freshStores(extra);
    const { useChat } = await import("@/hooks/useChat");
    const ref: { current: ReturnType<typeof useChat> } = { current: undefined as any };
    function Harness() { ref.current = useChat(); return null; }
    await mount(<Harness />);
    return { ...stores, chat: ref };
  }
  const AGENT_STREAM = (): (object | "[DONE]")[] => [
    { event: "route_decided", route: "agent", stream: "agui", confidence: 0.9 },
    { event: "session_ready", chat_id: "nuova", run_id: "r1" },
    { event: "run_started", run_id: "r1", chat_id: "nuova", seq: 1, model: "m", max_steps: 8, tools: ["terminal_run"] },
    { event: "text_delta", run_id: "r1", seq: 2, step: 1, content: "Provv" },
    { event: "action_proposed", run_id: "r1", seq: 3, action_id: "a1", step: 1, tool: "terminal_run", category: "terminal", arguments: { command: "ls" }, may_require_approval: false },
    { event: "action_running", run_id: "r1", seq: 4, action_id: "a1" },
    { event: "action_success", run_id: "r1", seq: 5, action_id: "a1", duration_ms: 5, audit_id: "x", result: { stdout: "file.txt\n", stderr: "", exit_code: 0 } },
    { event: "message", run_id: "r1", seq: 6, step: 2, content: "Ecco: file.txt" },
    { event: "run_finished", run_id: "r1", seq: 7, status: "completed", steps: 2, tool_calls: 1, duration_ms: 900 },
    "[DONE]",
  ];

  it("usa /chat/auto (non /chat/completions) con il corpo atteso e senza il campo `messages`", async () => {
    routes["POST /chat/auto"] = () => ({ sse: AGENT_STREAM() });
    const { chat } = await useChat({ activeChatId: "c1" });
    await act(async () => { await chat.current.sendMessage("elenca i file"); });
    await tick(100);
    expect(callsTo("POST /chat/completions")).toHaveLength(0);
    const body = bodyOf(callsTo("POST /chat/auto")[0]);
    expect(body).toMatchObject({ message: "elenca i file", chat_id: "c1", model: "auto", system_prompt: "sp", full_document_auto: true });
    expect(body.messages).toBeUndefined();
    expect(body.stream).toBeUndefined();
  });

  it("percorso agente: la risposta finale è il `message` canonico; l'esecuzione resta nello store con l'azione e l'output", async () => {
    routes["POST /chat/auto"] = () => ({ sse: AGENT_STREAM() });
    const { main, agent, chat } = await useChat();
    await act(async () => { await chat.current.sendMessage("elenca i file"); });
    await tick(100);
    const last = main.getState().messages.at(-1)!;
    expect(last.role).toBe("assistant");
    expect(last.content).toBe("Ecco: file.txt");
    expect(main.getState().isStreaming).toBe(false);
    expect(main.getState().streamingMessage).toBeNull();
    expect(main.getState().activeChatId).toBe("nuova");
    const run = agent.getState().run!;
    expect(run.status).toBe("completed");
    expect(run.actions[0]).toMatchObject({ status: "success", tool: "terminal_run" });
    expect(terminalOutput(run.actions[0].result)!.stdout).toBe("file.txt\n");
    expect(agent.getState().route).toMatchObject({ stream: "agui", route: "agent" });
  });

  it("percorso classico dentro /chat/auto: i token diventano la risposta e l'agente non si attiva", async () => {
    routes["POST /chat/auto"] = () => ({ sse: [
      { event: "route_decided", route: "direct", stream: "completions" },
      { event: "session_ready", chat_id: "c7" },
      { event: "reasoning", content: "ragiono" },
      { event: "sources", sources: [{ n: 1, doc_id: "d", filename: "a.pdf", pagina: 1, chunk_index: 0, text: "t", similarity: 0.5, relevance: 0.9, by_position: false }] },
      { choices: [{ delta: { content: "Ciao " } }] },
      { choices: [{ delta: { content: "mondo" } }] },
      "[DONE]",
    ] });
    const { main, agent, chat } = await useChat();
    await act(async () => { await chat.current.sendMessage("ciao"); });
    await tick(100);
    const last = main.getState().messages.at(-1)!;
    expect(last).toMatchObject({ role: "assistant", content: "Ciao mondo", reasoning: "ragiono" });
    expect(last.sources?.map((s) => s.n)).toEqual([1]);
    expect(main.getState().activeChatId).toBe("c7");
    expect(agent.getState().run).toBeNull();
    expect(agent.getState().route).toMatchObject({ stream: "completions", route: "direct" });
  });

  it("con agentMode=false si usa ancora /chat/completions", async () => {
    routes["POST /chat/completions"] = () => ({ sse: [{ choices: [{ delta: { content: "ok" } }] }, "[DONE]"] });
    const { main, chat } = await useChat();
    main.getState().updateSettings({ agentMode: false });
    await act(async () => { await chat.current.sendMessage("ciao"); });
    await tick(100);
    expect(callsTo("POST /chat/auto")).toHaveLength(0);
    expect(bodyOf(callsTo("POST /chat/completions")[0]).messages).toEqual([{ role: "user", content: "ciao" }]);
  });

  it("errore HTTP (es. 409 esecuzione già in corso): riquadro d'errore visibile, nessun messaggio assistente, chat sbloccata", async () => {
    routes["POST /chat/auto"] = () => ({ status: 409, body: { detail: "Esecuzione già in corso" } });
    const { main, agent, chat } = await useChat({ activeChatId: "c1" });
    await act(async () => { await chat.current.sendMessage("ciao"); });
    await tick(100);
    expect(main.getState().isStreaming).toBe(false);
    expect(main.getState().messages.filter((m) => m.role === "assistant")).toHaveLength(0);
    expect(runProblem(agent.getState().run)).toMatchObject({ kind: "error", code: "stream_error" });
  });

  it("run_error + run_finished failed: nessuna risposta inventata, errore nello store", async () => {
    routes["POST /chat/auto"] = () => ({ sse: [
      { event: "route_decided", route: "agent", stream: "agui" },
      { event: "run_started", run_id: "r1", seq: 1, model: "m", max_steps: 8, tools: [] },
      { event: "run_error", run_id: "r1", seq: 2, code: "loop_detected", message: "x" },
      { event: "run_finished", run_id: "r1", seq: 3, status: "failed", steps: 3, tool_calls: 2, duration_ms: 10 },
      "[DONE]",
    ] });
    const { main, agent, chat } = await useChat({ activeChatId: "c1" });
    await act(async () => { await chat.current.sendMessage("fai"); });
    await tick(100);
    expect(main.getState().messages.filter((m) => m.role === "assistant")).toHaveLength(0);
    expect(main.getState().isStreaming).toBe(false);
    expect(runProblem(agent.getState().run)).toMatchObject({ kind: "loop" });
  });

  it("un nuovo invio azzera l'esecuzione precedente", async () => {
    routes["POST /chat/auto"] = () => ({ sse: AGENT_STREAM() });
    const { agent, chat } = await useChat({ activeChatId: "c1" });
    await act(async () => { await chat.current.sendMessage("uno"); });
    await tick(100);
    expect(agent.getState().run!.runId).toBe("r1");
    routes["POST /chat/auto"] = () => ({ sse: [{ event: "route_decided", route: "direct", stream: "completions" }, { choices: [{ delta: { content: "x" } }] }, "[DONE]"] });
    await act(async () => { await chat.current.sendMessage("due"); });
    await tick(100);
    expect(agent.getState().run).toBeNull();
  });

  it("Stop con un'esecuzione in corso: chiama /agent/stop (non /chat/stop), chiude l'esecuzione come «stopped» e sblocca la chat", async () => {
    let release!: () => void;
    routes["POST /chat/auto"] = async (init) => {
      await new Promise<void>((r) => { release = r; init?.signal?.addEventListener("abort", () => r()); });
      return { sse: [] };
    };
    routes["POST /agent/stop"] = () => ({ body: {} });
    const { main, agent, chat } = await useChat({ activeChatId: "c1" });
    await act(async () => { void chat.current.sendMessage("lungo"); });
    await tick(20);
    agent.getState().dispatch(started());
    expect(main.getState().isStreaming).toBe(true);
    await act(async () => { await chat.current.stopStreaming(); });
    await tick(60);
    expect(callsTo("POST /agent/stop")).toHaveLength(1);
    expect(bodyOf(callsTo("POST /agent/stop")[0])).toEqual({ chat_id: "c1" });
    expect(callsTo("POST /chat/stop")).toHaveLength(0);
    expect(main.getState().isStreaming).toBe(false);
    void release;
  });
});

describe("ChatView con l'agente", () => {
  it("mentre l'agente lavora: niente vecchio spinner, testo provvisorio, pannello con azione; il modale compare per l'approvazione", async () => {
    const { main, agent } = await freshStores({ activeChatId: "c1" });
    main.getState().setStreaming(true);
    agent.getState().dispatch({ event: "route_decided", route: "agent", stream: "agui" });
    agent.getState().dispatch(started());
    agent.getState().dispatch(ev("text_delta", { step: 1, content: "Sto per fare" }));
    agent.getState().dispatch(proposed("a1", { may_require_approval: true }));
    agent.getState().dispatch(ev("human_approval_required", { action_id: "a1", approval: APPROVAL() }));
    const { default: ChatView } = await import("@/components/chat/ChatView");
    await mount(<ChatView />);
    expect(q("[data-testid=agent-panel]")).not.toBeNull();
    expect(host!.textContent).toContain("Sto per fare");
    expect(host!.textContent).not.toContain("Sto pensando");
    expect(qa("[data-testid=action-card]")).toHaveLength(1);
    expect(q("[data-testid=approval-modal]")).not.toBeNull();
    expect(q("[data-orb-tone=wait]")).not.toBeNull();
  });

  it("l'esecuzione di un'altra chat non si mostra nella chat attiva", async () => {
    const { agent } = await freshStores({ activeChatId: "altra" });
    agent.getState().dispatch(started());
    const { default: ChatView } = await import("@/components/chat/ChatView");
    await mount(<ChatView />);
    expect(q("[data-testid=agent-panel]")).toBeNull();
  });
});


// ============================================================================= Blocco 5.7b: output in diretta
const out = (id: string, stream: string, content: string, extra: Record<string, unknown> = {}) => ev("action_output", { action_id: id, stream, content, ...extra });

describe("action_output (stdout/stderr in diretta)", () => {
  it("i frammenti si accumulano per flusso e l'azione risulta in esecuzione", () => {
    const s = play([started(), proposed("a1"), out("a1", "stdout", "ri"), out("a1", "stdout", "ga 1\n"), out("a1", "stderr", "warn\n")]);
    expect(act1(s, "a1")).toMatchObject({ status: "running", live: { stdout: "riga 1\n", stderr: "warn\n", truncated: false } });
  });

  it("un frammento con `truncated` lo segna; un flusso sconosciuto vale stdout", () => {
    const s = play([started(), proposed("a1"), out("a1", "boh", "x", { truncated: true })]);
    expect(act1(s, "a1").live).toEqual({ stdout: "x", stderr: "", truncated: true });
  });

  it("frammento per un'azione sconosciuta, già conclusa o in attesa di approvazione: ignorato", () => {
    const base = [started(), proposed("a1")];
    expect(play([...base, out("fantasma", "stdout", "x")]).actions.map((a) => a.live)).toEqual([undefined]);
    const done = play([...base, ev("action_success", { action_id: "a1", result: { stdout: "vero", stderr: "", exit_code: 0 } }), out("a1", "stdout", "TARDIVO")]);
    expect(act1(done, "a1")).toMatchObject({ status: "success" });
    expect(act1(done, "a1").live).toBeUndefined();
    const waiting = play([...base, ev("human_approval_required", { action_id: "a1", approval: APPROVAL() }), out("a1", "stdout", "x")]);
    expect(act1(waiting, "a1").status).toBe("awaiting_approval");
  });

  it("frammenti duplicati (seq già visto) non si ripetono", () => {
    const st = started();
    const pr = proposed("a1");
    const o = out("a1", "stdout", "x");
    const s = play([st, pr, o, o]);
    expect(act1(s, "a1").live!.stdout).toBe("x");
  });

  it("in memoria si tiene la CODA oltre il tetto", () => {
    const big = "a".repeat(150_000);
    const s = play([started(), proposed("a1"), out("a1", "stdout", big), out("a1", "stdout", "b".repeat(100_000))]);
    const text = act1(s, "a1").live!.stdout;
    expect(text).toHaveLength(200_000);
    expect(text.endsWith("b".repeat(100_000))).toBe(true);
    expect(text.startsWith("a")).toBe(true);
  });

  it("actionOutput: in diretta usa il live; a fine azione il risultato definitivo sostituisce il live", () => {
    const running = play([started(), proposed("a1"), out("a1", "stdout", "parziale")]);
    expect(actionOutput(act1(running, "a1"))).toMatchObject({ stdout: "parziale", live: true, exitCode: null });
    const final = play([started(), proposed("a1"), out("a1", "stdout", "parziale"), ev("action_success", { action_id: "a1", result: { stdout: "parziale\ncompleto\n", stderr: "", exit_code: 0 } })]);
    expect(actionOutput(act1(final, "a1"))).toMatchObject({ stdout: "parziale\ncompleto\n", live: false, exitCode: 0 });
    // azione conclusa senza risultato da terminale: il live non si mostra più
    const cancelled = play([started(), proposed("a1"), out("a1", "stdout", "x"), ev("run_finished", { status: "stopped" })]);
    expect(actionOutput(act1(cancelled, "a1"))).toBeNull();
    expect(actionOutput(act1(play([started(), proposed("a1")]), "a1"))).toBeNull();
  });
});

describe("ActionCard: output in diretta", () => {
  async function cardOf(events: AguiEvent[]) {
    const { default: ActionCard } = await import("@/components/chat/agent/ActionCard");
    const st = play(events);
    await mount(<ActionCard action={st.actions[0]} />);
    return { ActionCard, st };
  }

  it("con output in arrivo la card in esecuzione si apre da sola e mostra stdout/stderr con «in diretta»", async () => {
    await cardOf([started(), proposed("a1"), out("a1", "stdout", "riga 1\n"), out("a1", "stderr", "attenzione\n")]);
    expect(q("[data-testid=action-body]")).not.toBeNull();
    expect(q("[data-testid=action-stdout]")!.textContent).toContain("riga 1");
    expect(q("[data-testid=action-stderr]")!.textContent).toContain("attenzione");
    expect(q("[data-testid=live-stdout]")).not.toBeNull();
    expect(q("[data-testid=live-stderr]")).not.toBeNull();
    expect(q("[data-testid=action-exit]")).toBeNull(); // il codice di uscita non esiste ancora
    expect(host!.textContent).not.toContain("Nessun output");
  });

  it("l'output cresce riga per riga senza richiudere la card; a fine azione compare il risultato con il codice di uscita e sparisce «in diretta»", async () => {
    const { ActionCard } = await cardOf([started(), proposed("a1"), out("a1", "stdout", "uno\n")]);
    const more = play([started(), proposed("a1"), out("a1", "stdout", "uno\n"), out("a1", "stdout", "due\n")]);
    await act(async () => { root!.render(<ActionCard action={more.actions[0]} />); });
    expect(q("[data-testid=action-stdout] pre")!.textContent).toBe("uno\ndue\n");
    const done = play([started(), proposed("a1"), out("a1", "stdout", "uno\ndue\n"), ev("action_success", { action_id: "a1", duration_ms: 900, result: { stdout: "uno\ndue\n", stderr: "", exit_code: 0 } })]);
    await act(async () => { root!.render(<ActionCard action={done.actions[0]} />); });
    expect(q("[data-testid=live-stdout]")).toBeNull();
    expect(q("[data-testid=action-exit]")!.textContent).toContain("0");
    expect(q("[data-testid=action-stdout] pre")!.textContent).toBe("uno\ndue\n");
  });

  it("se l'utente chiude la card in diretta, la sua scelta vince anche quando arriva altro output", async () => {
    const { ActionCard } = await cardOf([started(), proposed("a1"), out("a1", "stdout", "uno\n")]);
    await click(q("button")!);
    expect(q("[data-testid=action-body]")).toBeNull();
    const more = play([started(), proposed("a1"), out("a1", "stdout", "uno\n"), out("a1", "stdout", "due\n")]);
    await act(async () => { root!.render(<ActionCard action={more.actions[0]} />); });
    expect(q("[data-testid=action-body]")).toBeNull();
  });

  it("output troncato dal backend: etichetta «troncato»", async () => {
    await cardOf([started(), proposed("a1"), out("a1", "stdout", "x", { truncated: true })]);
    expect(q("[data-testid=action-stdout]")!.textContent).toContain("troncato");
  });
});

describe("errore con dettaglio del backend", () => {
  it("invalid_model_output: testo italiano + ultima risposta del modello in un riquadro a parte", async () => {
    const run = play([started(), ev("run_error", { code: "invalid_model_output", message: "Il modello non ha prodotto una chiamata valida: JSON rotto. Ultima risposta ricevuta: «**Planning** blah»" }), ev("run_finished", { status: "failed" })]);
    const p = runProblem(run)!;
    expect(p.message).toBe("Il modello non è riuscito a scrivere una chiamata valida allo strumento.");
    expect(p.detail).toContain("Ultima risposta ricevuta: «**Planning** blah»");
    const { default: Box } = await import("@/components/chat/agent/AgentErrorBox");
    await mount(<Box run={run} />);
    expect(q("[data-testid=agent-error-detail]")!.textContent).toContain("**Planning** blah");
  });

  it("errore col messaggio già uguale al testo tradotto o sconosciuto: nessun dettaglio duplicato", () => {
    expect(runProblem(play([started(), ev("run_error", { code: "llm_timeout", message: "Il modello non ha risposto in tempo." })]))!.detail).toBeUndefined();
    expect(runProblem(play([started(), ev("run_error", { code: "mai_visto", message: "Testo" })]))!.detail).toBeUndefined();
  });
});


// ============================================================ Blocco 5.8: Traduttore di sicurezza
const EXPLAIN = "Cancello tutti i file dentro la cartella di lavoro.";
const APPROVAL_CODE = (over: Record<string, unknown> = {}) => ({
  ...APPROVAL(),
  details: { language: "bash", code: "find /workspace -delete", timeout_s: 30, network_requested: false, code_sha256: "abc", code_chars: 23, human_explanation: EXPLAIN, ...over },
});

describe("explanationOf", () => {
  it("legge la spiegazione dalla richiesta di approvazione, altrimenti dagli argomenti; vuota/assente = null", () => {
    const withApproval = play([started(), proposed("a1", { arguments: { command: "x", human_explanation: "dagli argomenti" } }), ev("human_approval_required", { action_id: "a1", approval: APPROVAL_CODE() })]);
    expect(explanationOf(act1(withApproval, "a1"))).toBe(EXPLAIN);
    const onlyArgs = play([started(), proposed("a1", { arguments: { human_explanation: "  dagli argomenti  " } })]);
    expect(explanationOf(act1(onlyArgs, "a1"))).toBe("dagli argomenti");
    expect(explanationOf(act1(play([started(), proposed("a1", { arguments: { human_explanation: "   " } })]), "a1"))).toBeNull();
    expect(explanationOf(act1(play([started(), proposed("a1")]), "a1"))).toBeNull();
    expect(explanationOf(act1(play([started(), proposed("a1", { arguments: { human_explanation: 5 } })]), "a1"))).toBeNull();
  });

  it("cambiare solo la spiegazione non nasconde una chiamata ripetuta (stessa azione, 3 fallimenti)", () => {
    const f = (id: string, text: string) => [proposed(id, { arguments: { command: "ls", human_explanation: text } }), ev("action_failed", { action_id: id, code: "exit_nonzero", message: "m", recoverable: true }), proposed(`${id}o`, { arguments: { command: "ok" + id } }), ev("action_success", { action_id: `${id}o` })];
    const s = play([started(), ...f("a", "Prima spiegazione."), ...f("b", "Seconda spiegazione."), ...f("c", "Terza spiegazione.")]);
    expect(detectStruggle(s)).toMatchObject({ level: "loop", repeatedCalls: 3 });
  });
});

describe("ApprovalModal: spiegazione in evidenza", () => {
  async function openWith(approval: Record<string, unknown>, args: Record<string, unknown> = { language: "bash", code: "x" }) {
    const { agent } = await freshStores();
    agent.getState().dispatch(started());
    agent.getState().dispatch(proposed("a1", { arguments: args, may_require_approval: true }));
    agent.getState().dispatch(ev("human_approval_required", { action_id: "a1", approval }));
    const { default: ApprovalModal } = await import("@/components/chat/agent/ApprovalModal");
    await mount(<ApprovalModal />);
  }

  it("mostra la spiegazione in grande, PRIMA del codice, con l'avvertenza che è scritta dall'agente", async () => {
    await openWith(APPROVAL_CODE());
    const box = q("[data-testid=approval-explanation-box]")!;
    expect(q("[data-testid=approval-explanation]")!.textContent).toBe(EXPLAIN);
    expect(q("[data-testid=approval-explanation]")!.className).toContain("text-base");
    expect(box.textContent).toContain("non verificata");
    const code = q("[data-testid=approval-code-box]")!;
    expect(box.compareDocumentPosition(code) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(q("[data-testid=approval-explanation-missing]")).toBeNull();
  });

  it("il codice resta sempre visibile con linguaggio, tempo massimo e rete; gli avvisi del sistema sono etichettati", async () => {
    await openWith({ ...APPROVAL_CODE({ network_requested: true }), reasons: ["Accesso alla rete («curl»)"] });
    expect(q("[data-testid=approval-code]")!.textContent).toBe("find /workspace -delete");
    expect(q("[data-testid=approval-code-box]")!.textContent).toContain("bash");
    expect(q("[data-testid=approval-meta]")!.textContent).toBe("Tempo massimo: 30 s · Richiede l'accesso alla rete");
    expect(q("[data-testid=approval-reasons]")!.textContent).toContain("Accesso alla rete");
    expect(document.body.textContent).toContain("Avvisi di sicurezza del sistema");
    // la spiegazione non si ripete nel JSON dei dettagli e l'impronta tecnica non si mostra
    expect(document.body.textContent).not.toContain("code_sha256");
  });

  it("senza spiegazione: avviso ambra «leggi con attenzione il codice», il codice c'è comunque", async () => {
    await openWith(APPROVAL_CODE({ human_explanation: null }));
    expect(q("[data-testid=approval-explanation-box]")).toBeNull();
    expect(q("[data-testid=approval-explanation-missing]")!.textContent).toContain("leggi con attenzione il codice");
    expect(q("[data-testid=approval-code]")).not.toBeNull();
  });

  it("senza codice nei dettagli (altro tipo di azione) si mostra il JSON dei dettagli, senza la spiegazione", async () => {
    await openWith({ ...APPROVAL(), details: { command: "rm -rf build", human_explanation: EXPLAIN } });
    expect(q("[data-testid=approval-details]")!.textContent).toContain("rm -rf build");
    expect(q("[data-testid=approval-details]")!.textContent).not.toContain("human_explanation");
    expect(q("[data-testid=approval-explanation]")!.textContent).toBe(EXPLAIN);
  });

  it("la spiegazione non è HTML: un testo con tag resta testo", async () => {
    await openWith(APPROVAL_CODE({ human_explanation: "<img src=x onerror=alert(1)> cancello tutto" }));
    expect(q("[data-testid=approval-explanation]")!.textContent).toContain("<img src=x");
    expect(q("[data-testid=approval-explanation] img")).toBeNull();
  });
});

describe("ActionCard: spiegazione nell'intestazione", () => {
  it("mostra la spiegazione al posto del comando tecnico e la toglie dall'elenco argomenti", async () => {
    const { default: ActionCard } = await import("@/components/chat/agent/ActionCard");
    const st = play([started(), proposed("a1", { arguments: { language: "bash", code: "rm -rf x", human_explanation: "Elimino la cartella x." } })]);
    await mount(<ActionCard action={st.actions[0]} />);
    expect(q("[data-testid=action-explanation]")!.textContent).toBe("Elimino la cartella x.");
    await click(q("button")!);
    const body = q("[data-testid=action-body]")!.textContent!;
    expect(body).toContain("rm -rf x");
    expect(body).not.toContain("human_explanation");
  });

  it("senza spiegazione si vede il riassunto tecnico degli argomenti", async () => {
    const { default: ActionCard } = await import("@/components/chat/agent/ActionCard");
    await mount(<ActionCard action={play([started(), proposed("a1", { arguments: { command: "ls -la" } })]).actions[0]} />);
    expect(q("[data-testid=action-explanation]")).toBeNull();
    expect(host!.textContent).toContain("ls -la");
  });
});
