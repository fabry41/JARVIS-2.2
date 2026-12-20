import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

// ---------------------------------------------------------------------------
// Backend finto: ogni rotta è "METODO /percorso". Una risposta può essere JSON oppure uno stream SSE.
// ---------------------------------------------------------------------------
type Reply = { status?: number; body?: unknown; sse?: (object | "[DONE]")[] };
type Handler = (init?: RequestInit) => Reply | Promise<Reply>;
type Call = { key: string; init?: RequestInit };
let routes: Record<string, Handler>;
let calls: Call[];
const enc = new TextEncoder();

function mockFetch() {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url).replace("http://localhost:8000", "");
    const key = `${init?.method ?? "GET"} ${u}`;
    calls.push({ key, init });
    const handler = routes[key];
    const reply = handler ? await handler(init) : { status: 200, body: [] };
    const status = reply.status ?? 200;
    const text = (reply.sse ?? []).map((e) => `data: ${e === "[DONE]" ? e : JSON.stringify(e)}\n\n`).join("");
    const body = reply.sse
      ? new ReadableStream<Uint8Array>({ start(c) { c.enqueue(enc.encode(text)); c.close(); } })
      : undefined;
    return { ok: status < 400, status, statusText: "x", json: async () => reply.body ?? {}, body } as any;
  }));
  vi.stubGlobal("WebSocket", class { onopen: any; onmessage: any; onclose: any; close() {} });
}

const tick = (ms = 60) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
const callsTo = (key: string) => calls.filter((c) => c.key === key);
const bodyOf = (c: Call) => JSON.parse(c.init!.body as string);

const doc = (over: Record<string, unknown> = {}) => ({
  id: "d1", filename: "analisi.pdf", file_size: 2_500_000, mime_type: "application/pdf", doc_type: "appunti",
  corso: "Analisi 1", professore: "Rossi", anno: "2024", argomento: "Derivate", status: "indexed",
  status_detail: null, page_count: 12, chunk_count: 40, embedding_model: "m", created_at: "2026-10-01T10:00:00",
  ...over,
});

let root: Root | null = null;
let host: HTMLDivElement | null = null;
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
  routes = {};
  mockFetch();
  window.scrollTo = vi.fn() as any;
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(async () => {
  vi.useRealTimers();
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  vi.unstubAllGlobals();
});

async function freshStore(persisted: Record<string, unknown> = { token: "t", username: "u" }) {
  localStorage.setItem("jarvis-store", JSON.stringify({ state: persisted, version: 0 }));
  // Questi test verificano la chat classica (/chat/completions): la modalità agente ha i suoi test in agui.test.tsx.
  const st = (await import("@/store")).useJarvisStore;
  st.getState().updateSettings({ agentMode: false });
  return st;
}
const button = (re: RegExp, scope: ParentNode = host!) =>
  Array.from(scope.querySelectorAll("button")).find((b) => re.test(b.textContent ?? "") || re.test(b.getAttribute("aria-label") ?? "")) as HTMLButtonElement;

/** Monta un componente "arnese" che espone il valore di un hook. */
async function useHook<T>(importer: () => Promise<{ hook: () => T }>) {
  const { hook } = await importer();
  const ref: { current: T } = { current: undefined as T };
  function Harness() { ref.current = hook(); return null; }
  await mount(<Harness />);
  return ref;
}

// ---------------------------------------------------------------------------
describe("scelta dei documenti per la chat", () => {
  it("chat nuova: la scelta resta locale (nessuna chiamata) e viaggia con la prima domanda", async () => {
    const store = await freshStore();
    routes["POST /chat/completions"] = () => ({ sse: [{ event: "session_ready", chat_id: "c1" }, { choices: [{ delta: { content: "ok" } }] }, "[DONE]"] });
    const docs = await useHook(async () => ({ hook: (await import("@/hooks/useChatDocuments")).useChatDocuments }));
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));

    await act(async () => { await docs.current.toggleDocument("d1"); await docs.current.toggleDocument("d2"); });
    expect(store.getState().selectedDocIds).toEqual(["d1", "d2"]);
    expect(calls.length).toBe(0);

    await act(async () => { await chat.current.sendMessage("riassumi"); });
    await tick(100);
    const body = bodyOf(callsTo("POST /chat/completions")[0]);
    expect(body.doc_filters).toEqual({ doc_ids: ["d1", "d2"] });
    expect(body.search_all).toBeUndefined();
    expect(store.getState().activeChatId).toBe("c1");
    expect(store.getState().selectedDocIds).toEqual(["d1", "d2"]);      // la scelta non si perde quando nasce la chat
  });

  it("senza scelta non manda nulla; con la ricerca globale manda solo search_all (gli id vincerebbero)", async () => {
    const { documentScope } = await import("@/hooks/useChat");
    expect(documentScope(false, [])).toEqual({});
    expect(documentScope(false, ["a"])).toEqual({ doc_filters: { doc_ids: ["a"] } });
    expect(documentScope(true, ["a"])).toEqual({ search_all: true });
  });

  it("chat esistente: ogni modifica si salva con PUT e si prende la risposta del server", async () => {
    const store = await freshStore({ token: "t", username: "u", activeChatId: "c1" });
    routes["PUT /chats/c1/documents"] = (init) => {
      const ids = JSON.parse(init!.body as string).doc_ids as string[];
      return { body: { chat_id: "c1", doc_ids: ids, documents: [], searching: ids.length > 0, removed_ids: [] } };
    };
    const docs = await useHook(async () => ({ hook: (await import("@/hooks/useChatDocuments")).useChatDocuments }));
    await act(async () => { await docs.current.toggleDocument("d1"); });
    expect(bodyOf(callsTo("PUT /chats/c1/documents")[0])).toEqual({ doc_ids: ["d1"] });
    expect(store.getState().selectedDocIds).toEqual(["d1"]);
    await act(async () => { await docs.current.toggleDocument("d1"); });
    expect(bodyOf(callsTo("PUT /chats/c1/documents")[1])).toEqual({ doc_ids: [] });
    expect(store.getState().selectedDocIds).toEqual([]);
  });

  it("se il salvataggio fallisce torna alla scelta di prima e lo dice", async () => {
    const store = await freshStore({ token: "t", username: "u", activeChatId: "c1" });
    routes["PUT /chats/c1/documents"] = () => ({ status: 422, body: { message: "Documenti non trovati: d9." } });
    const docs = await useHook(async () => ({ hook: (await import("@/hooks/useChatDocuments")).useChatDocuments }));
    await act(async () => { await docs.current.toggleDocument("d9"); });
    expect(store.getState().selectedDocIds).toEqual([]);
    expect(store.getState().docsNotice).toEqual({ kind: "error", message: expect.stringContaining("Documenti non trovati: d9.") });
  });

  it("risposte fuori ordine: conta solo l'ultima modifica", async () => {
    const store = await freshStore({ token: "t", username: "u", activeChatId: "c1" });
    let releaseFirst: () => void = () => {};
    const firstGate = new Promise<void>((r) => { releaseFirst = r; });
    let n = 0;
    routes["PUT /chats/c1/documents"] = async (init) => {
      const ids = JSON.parse(init!.body as string).doc_ids as string[];
      if (++n === 1) await firstGate;                       // la prima risposta arriva dopo la seconda
      return { body: { chat_id: "c1", doc_ids: ids, documents: [], searching: true, removed_ids: [] } };
    };
    const docs = await useHook(async () => ({ hook: (await import("@/hooks/useChatDocuments")).useChatDocuments }));
    let first!: Promise<void>;
    await act(async () => { first = docs.current.toggleDocument("d1"); });
    await act(async () => { await docs.current.toggleDocument("d2"); });
    expect(store.getState().selectedDocIds).toEqual(["d1", "d2"]);
    await act(async () => { releaseFirst(); await first; });
    expect(store.getState().selectedDocIds).toEqual(["d1", "d2"]);      // la risposta vecchia ({d1}) non la sovrascrive
  });

  it("cambiare chat azzera scelta e ricerca globale; aprire una chat rilegge i suoi doc_ids", async () => {
    const store = await freshStore();
    routes["GET /chats/c9"] = () => ({ body: { id: "c9", title: "x", is_pinned: false, created_at: "t", updated_at: "t", message_count: 0, messages: [], doc_ids: ["d4", "d5"] } });
    store.getState().setSelectedDocIds(["d1"]);
    store.getState().setSearchAll(true);
    store.getState().setActiveChat(null);
    expect(store.getState().selectedDocIds).toEqual([]);
    expect(store.getState().searchAll).toBe(false);

    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.loadChatHistory("c9"); });
    expect(store.getState().selectedDocIds).toEqual(["d4", "d5"]);
  });

  it("eliminare un documento lo toglie anche dalla scelta", async () => {
    const store = await freshStore();
    store.getState().setDocuments([doc(), doc({ id: "d2" })] as any);
    store.getState().setSelectedDocIds(["d1", "d2"]);
    store.getState().removeDocument("d1");
    expect(store.getState().documents.map((d) => d.id)).toEqual(["d2"]);
    expect(store.getState().selectedDocIds).toEqual(["d2"]);
  });
});

// ---------------------------------------------------------------------------
describe("eventi dei documenti durante la risposta", () => {
  async function ask(events: object[]) {
    routes["POST /chat/completions"] = () => ({ sse: [{ event: "session_ready", chat_id: "c1" }, ...events, { choices: [{ delta: { content: "ok" } }] }, "[DONE]"] });
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.sendMessage("domanda"); });
    await tick(100);
    return chat;
  }

  it("documents_skipped avvisa solo se in libreria ci sono documenti utilizzabili", async () => {
    const store = await freshStore();
    await ask([{ event: "documents_skipped", reason: "no_documents_selected" }]);
    expect(store.getState().docsNotice).toBeNull();                      // libreria vuota: niente da segnalare

    store.getState().setDocuments([doc()] as any);
    await act(async () => {});
    routes["POST /chat/completions"] = () => ({ sse: [{ event: "documents_skipped", reason: "no_documents_selected" }, { choices: [{ delta: { content: "ok" } }] }, "[DONE]"] });
    store.getState().setActiveChat(null);
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.sendMessage("altra domanda"); });
    await tick(100);
    expect(store.getState().docsNotice?.kind).toBe("skipped");
  });

  it("nessun passaggio pertinente e ricerca non disponibile hanno il loro avviso", async () => {
    const store = await freshStore();
    await ask([{ event: "no_relevant_documents", best_similarity: 0.1, threshold: 0.3 }]);
    expect(store.getState().docsNotice?.kind).toBe("no_relevant");
    expect(store.getState().docsNotice?.message).toContain("la risposta non si basa su di essi");
    store.getState().setActiveChat(null);
    // Con il catalogo (domande sui file stessi) l'avviso non nega che i documenti siano stati usati.
    await ask([{ event: "no_relevant_documents", best_similarity: 0.1, threshold: 0.3, catalog_count: 4 }]);
    expect(store.getState().docsNotice?.message).toContain("elenco dei tuoi file");
    store.getState().setActiveChat(null);
    await ask([{ event: "documents_unavailable", detail: "Qdrant non risponde" }]);
    expect(store.getState().docsNotice?.kind).toBe("unavailable");
    expect(store.getState().docsNotice?.message).toContain("Qdrant non risponde");
  });

  it("full_document segnala se il modello ha letto tutto il file, il testo inviato o solo una parte", async () => {
    const store = await freshStore();
    await ask([{ event: "full_document", mode: "whole", files: 1, pages: 25, last_page: 25, total_pages: 25, truncated: false, next_page: 0 }]);
    expect(store.getState().docsNotice?.kind).toBe("full_document");
    expect(store.getState().docsNotice?.message).toContain("Documento intero");
    expect(store.getState().docsNotice?.message).toContain("25 pagine");
    store.getState().setActiveChat(null);
    await ask([{ event: "full_document", mode: "text", files: 1, pages: 30, last_page: 30, total_pages: 90, truncated: true, next_page: 31 }]);
    expect(store.getState().docsNotice?.message).toContain("fino alla 30 su 90");
    expect(store.getState().docsNotice?.message).toContain("continua dalla pagina 31");
    store.getState().setActiveChat(null);
    await ask([{ event: "full_document", mode: "text", files: 1, pages: 3, last_page: 3, total_pages: 3, truncated: false, next_page: 0 }]);
    expect(store.getState().docsNotice?.message).toContain("tutte le 3 pagine");
  });

  it("search_queries mostra le parole chiave scelte dall'IA e sparisce alla domanda successiva", async () => {
    const store = await freshStore();
    const chat = await ask([{ event: "search_queries", queries: ["teorema di Rolle", " ", 5, "punti stazionari"] }]);
    expect(store.getState().searchQueries).toEqual(["teorema di Rolle", "punti stazionari"]);
    const { default: DocsNotice } = await import("@/components/chat/DocsNotice");
    await mount(<DocsNotice />);
    expect(host!.textContent).toContain("Ho cercato:");
    expect(host!.textContent).toContain("teorema di Rolle");
    routes["POST /chat/completions"] = () => ({ sse: [{ choices: [{ delta: { content: "ok" } }] }, "[DONE]"] });
    await act(async () => { await chat.current.sendMessage("seconda"); });
    await tick(100);
    expect(store.getState().searchQueries).toEqual([]);
  });

  it("la richiesta porta l'interruttore del documento intero (acceso di default)", async () => {
    const store = await freshStore();
    await ask([]);
    expect(bodyOf(callsTo("POST /chat/completions")[0]).full_document_auto).toBe(true);
    store.getState().updateSettings({ fullDocumentAuto: false });
    store.getState().setActiveChat(null);
    await ask([]);
    expect(bodyOf(callsTo("POST /chat/completions")[1]).full_document_auto).toBe(false);
  });

  it("l'avviso si chiude a mano e sparisce alla domanda successiva; gli eventi non finiscono nel testo", async () => {
    const store = await freshStore();
    const chat = await ask([{ event: "no_relevant_documents", best_similarity: 0.1, threshold: 0.3 }]);
    expect(store.getState().messages.at(-1)!.content).toBe("ok");
    routes["POST /chat/completions"] = () => ({ sse: [{ choices: [{ delta: { content: "ancora" } }] }, "[DONE]"] });
    await act(async () => { await chat.current.sendMessage("seconda"); });
    await tick(100);
    expect(store.getState().docsNotice).toBeNull();

    const { default: DocsNotice } = await import("@/components/chat/DocsNotice");
    await act(async () => { store.getState().setDocsNotice({ kind: "error", message: "Errore di prova" }); });
    await mount(<DocsNotice />);
    expect(host!.querySelector('[role="alert"]')!.textContent).toContain("Errore di prova");
    await act(async () => { button(/Chiudi avviso/).click(); });
    await tick(400);
    expect(host!.textContent).not.toContain("Errore di prova");
  });
});

// ---------------------------------------------------------------------------
describe("vista Documenti", () => {
  const library = () => [
    doc(),
    doc({ id: "d2", filename: "slide-fisica.pdf", doc_type: "slide", corso: "Fisica", professore: null, anno: null, argomento: null, status: "stale", status_detail: "Indicizzato con un altro modello." }),
    doc({ id: "d3", filename: "scansione.pdf", status: "ocr_error", status_detail: "Nessun testo estraibile.", page_count: 0, chunk_count: 0 }),
  ];

  async function openView(extra: Record<string, unknown> = {}) {
    const store = await freshStore({ token: "t", username: "u", ...extra });
    routes["GET /documents"] = () => ({ body: library() });
    const { default: View } = await import("@/components/documents/DocumentsView");
    await mount(<View />);
    await tick(150);
    return store;
  }

  it("mostra i documenti con tipo, stato, metadati e il motivo degli errori", async () => {
    await openView();
    const text = host!.textContent!;
    for (const t of ["analisi.pdf", "slide-fisica.pdf", "scansione.pdf", "Indicizzato", "Da reindicizzare", "Errore OCR"]) expect(text).toContain(t);
    expect(text).toContain("Analisi 1 · Rossi · 2024 · Derivate");
    expect(text).toContain("12 pagine");
    expect(text).toContain("Nessun testo estraibile.");
    expect(host!.querySelector('[aria-label="Documenti"]')!.children.length).toBe(3);
  });

  it("cerca per testo e filtra per tipo, e permette di azzerare", async () => {
    await openView();
    const input = host!.querySelector('input[aria-label="Cerca documenti"]') as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => { setter.call(input, "FISICA"); input.dispatchEvent(new Event("input", { bubbles: true })); });
    await tick(400);
    expect(host!.textContent).toContain("slide-fisica.pdf");
    expect(host!.textContent).not.toContain("analisi.pdf");

    await act(async () => { setter.call(input, "inesistente"); input.dispatchEvent(new Event("input", { bubbles: true })); });
    await tick(400);
    expect(host!.textContent).toContain("Nessun documento corrisponde.");
    await act(async () => { button(/Azzera ricerca e filtri/).click(); });
    await tick(400);
    expect(host!.querySelector('[aria-label="Documenti"]')!.children.length).toBe(3);

    await act(async () => { button(/^Slide$/).click(); });
    await tick(400);
    expect(host!.querySelector('[aria-label="Documenti"]')!.children.length).toBe(1);
    expect(button(/^Slide$/).getAttribute("aria-pressed")).toBe("true");
  });

  it("senza documenti mostra l'invito a caricare il primo file", async () => {
    await freshStore();
    routes["GET /documents"] = () => ({ body: [] });
    const { default: View } = await import("@/components/documents/DocumentsView");
    await mount(<View />);
    await tick(150);
    expect(host!.textContent).toContain("Nessun documento");
    expect(button(/Carica il primo file/)).toBeTruthy();
  });

  it("\"Usa in chat\" sceglie e toglie il documento per la chat", async () => {
    const store = await openView();
    const card = (name: string) => Array.from(host!.querySelectorAll("li")).find((li) => li.textContent!.includes(name))!;
    await act(async () => { button(/Usa in chat/, card("analisi.pdf")).click(); });
    expect(store.getState().selectedDocIds).toEqual(["d1"]);
    expect(button(/In uso/, card("analisi.pdf")).getAttribute("aria-pressed")).toBe("true");
    expect(button(/Usa in chat/, card("slide-fisica.pdf"))).toBeUndefined();   // un documento "stale" non è utilizzabile
    await act(async () => { button(/In uso/, card("analisi.pdf")).click(); });
    expect(store.getState().selectedDocIds).toEqual([]);
  });

  it("elimina dopo conferma; se il server rifiuta, il documento resta e si legge il motivo", async () => {
    await openView();
    routes["DELETE /documents/d1"] = () => ({ status: 503, body: { message: "Qdrant non raggiungibile: il documento non è stato eliminato. Riprova." } });
    await act(async () => { button(/Elimina analisi\.pdf/).click(); });
    await tick(300);
    expect(host!.textContent).toContain("Eliminare il documento?");
    await act(async () => { button(/^Elimina$/).click(); });
    await tick(100);
    expect(host!.querySelector('[role="alert"]')!.textContent).toContain("Qdrant non raggiungibile");
    expect(host!.textContent).toContain("analisi.pdf");

    routes["DELETE /documents/d1"] = () => ({ status: 204 });
    await act(async () => { button(/^Elimina$/).click(); });
    await tick(500);
    expect(callsTo("DELETE /documents/d1").length).toBe(2);
    expect(host!.querySelector('[aria-label="Documenti"]')!.textContent).not.toContain("analisi.pdf");
  });

  it("reindicizza i documenti da rifare e poi segue l'elaborazione finché non finisce", async () => {
    await openView();
    expect(host!.textContent).toContain("1 documento è stato indicizzato con un altro modello");
    routes["POST /documents/reindex"] = () => ({ status: 202, body: { queued: 1, document_ids: ["d2"] } });
    routes["GET /documents"] = () => ({ body: [doc(), doc({ id: "d2", filename: "slide-fisica.pdf", status: "processing" }), doc({ id: "d3", status: "ocr_error" })] });
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    await act(async () => { button(/^Reindicizza$/).click(); });
    await tick(100);
    expect(host!.textContent).toContain("Reindicizzazione avviata per 1 documento.");
    expect(host!.textContent).toContain("In elaborazione");

    routes["GET /documents"] = () => ({ body: [doc(), doc({ id: "d2", filename: "slide-fisica.pdf", status: "indexed" }), doc({ id: "d3", status: "ocr_error" })] });
    const before = callsTo("GET /documents").length;
    await act(async () => { await vi.advanceTimersByTimeAsync(2600); });
    await tick(100);
    expect(callsTo("GET /documents").length).toBeGreaterThan(before);
    expect(host!.textContent).not.toContain("In elaborazione");
  });

  it("reindicizza un singolo documento seguendo l'avanzamento", async () => {
    await openView();
    routes["POST /documents/d3/reindex"] = () => ({ sse: [
      { event: "reindex_started", document: doc({ id: "d3", status: "processing" }) },
      { event: "progress", document_id: "d3", stage: "embedding", message: "Calcolo gli embedding", percent: 60 },
      { event: "done", document_id: "d3", document: doc({ id: "d3", filename: "scansione.pdf", status: "indexed" }) },
    ] });
    await act(async () => { button(/Reindicizza scansione\.pdf/).click(); });
    await tick(200);
    const li = Array.from(host!.querySelectorAll("li")).find((x) => x.textContent!.includes("scansione.pdf"))!;
    expect(li.textContent).toContain("Indicizzato");
    expect(li.querySelector('[role="progressbar"]')).toBeNull();
  });
});

// ---------------------------------------------------------------------------
describe("caricamento", () => {
  async function pickFile(name: string) {
    const input = host!.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["%PDF-1.4 x"], name, { type: "application/pdf" });
    Object.defineProperty(input, "files", { configurable: true, value: [file] });
    await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
    return file;
  }
  async function typeInto(label: string, value: string) {
    const input = host!.querySelector(`input[id="${label.toLowerCase().replace(/\s+/g, "-")}"]`) as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => { setter.call(input, value); input.dispatchEvent(new Event("input", { bubbles: true })); });
  }
  async function openUpload() {
    const store = await freshStore();
    routes["GET /documents"] = () => ({ body: [] });
    const { default: View } = await import("@/components/documents/DocumentsView");
    await mount(<View />);
    await tick(150);
    await act(async () => { button(/Carica il primo file/).click(); });
    await tick(300);
    return store;
  }

  it("manda file e metadati (multipart) e segue l'elaborazione fino a \"Indicizzato\"", async () => {
    const store = await openUpload();
    routes["POST /upload"] = () => ({ sse: [
      { event: "document_created", document: doc({ id: "n1", filename: "nuovo.pdf", status: "processing", page_count: 0, chunk_count: 0 }) },
      { event: "progress", document_id: "n1", stage: "parsing", message: "Leggo il PDF", percent: 30 },
      { event: "done", document_id: "n1", document: doc({ id: "n1", filename: "nuovo.pdf", status: "indexed" }) },
    ] });
    await pickFile("nuovo.pdf");
    const select = host!.querySelector("select") as HTMLSelectElement;
    await act(async () => { select.value = "slide"; select.dispatchEvent(new Event("change", { bubbles: true })); });
    await typeInto("Categoria o progetto", "Fisica 2");
    await act(async () => { button(/^Carica$/).click(); });
    await tick(300);

    const form = callsTo("POST /upload")[0].init!.body as FormData;
    expect((form.get("file") as File).name).toBe("nuovo.pdf");
    expect(form.get("doc_type")).toBe("slide");
    expect(form.get("corso")).toBe("Fisica 2");
    expect(form.has("professore")).toBe(false);                          // i campi vuoti non si mandano
    expect(new Headers(callsTo("POST /upload")[0].init!.headers as any).get("Content-Type")).toBeNull();   // lo imposta il browser col boundary
    expect(store.getState().uploads).toEqual([]);
    expect(store.getState().documents.map((d) => d.id)).toEqual(["n1"]);
    expect(host!.textContent).toContain("nuovo.pdf");
    expect(host!.textContent).toContain("Indicizzato");
  });

  it("un duplicato (409) o un file rifiutato mostra il messaggio del server e si può chiudere", async () => {
    const store = await openUpload();
    routes["POST /upload"] = () => ({ status: 409, body: { message: "'nuovo.pdf' è già stato caricato (documento d9)." } });
    await pickFile("nuovo.pdf");
    await act(async () => { button(/^Carica$/).click(); });
    await tick(300);
    expect(host!.querySelector('[role="alert"]')!.textContent).toContain("è già stato caricato");
    expect(store.getState().uploads[0].status).toBe("error");
    await act(async () => { button(/Chiudi l'errore di nuovo\.pdf/).click(); });
    await tick(400);
    expect(store.getState().uploads).toEqual([]);
  });

  it("accetta solo PDF: gli altri file vengono scartati con un avviso", async () => {
    await openUpload();
    const input = host!.querySelector('input[type="file"]') as HTMLInputElement;
    const files = [new File(["x"], "foto.gif", { type: "image/gif" }), new File(["%PDF"], "ok.pdf", { type: "application/pdf" })];
    Object.defineProperty(input, "files", { configurable: true, value: files });
    await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
    expect(host!.textContent).toContain("1 file ignorato");
    expect(host!.querySelector('ul[aria-label="File scelti"]')!.textContent).toContain("ok.pdf");
    expect(host!.querySelector('ul[aria-label="File scelti"]')!.textContent).not.toContain("foto.gif");
  });
});

// ---------------------------------------------------------------------------
describe("selettore documenti nella chat", () => {
  it("elenca i documenti, li sceglie e mostra quanti sono; la ricerca globale ha la sua etichetta", async () => {
    const store = await freshStore();
    routes["GET /documents"] = () => ({ body: [doc(), doc({ id: "d2", filename: "vecchio.pdf", status: "stale" })] });
    const { default: Picker } = await import("@/components/chat/DocumentPicker");
    await mount(<Picker />);
    await tick(100);
    expect(button(/Documenti della chat/).textContent).toBe("Documenti");

    await act(async () => { button(/Documenti della chat/).click(); });
    await tick(250);
    const rows = Array.from(host!.querySelectorAll('[role="checkbox"]')) as HTMLButtonElement[];
    expect(rows.length).toBe(2);
    expect(rows[1].disabled).toBe(true);                                  // "stale": non utilizzabile
    await act(async () => { rows[0].click(); });
    expect(store.getState().selectedDocIds).toEqual(["d1"]);
    expect(button(/Documenti della chat/).textContent).toBe("1 documento");

    await act(async () => { (host!.querySelector('[role="switch"]') as HTMLButtonElement).click(); });
    expect(store.getState().searchAll).toBe(true);
    expect(button(/Documenti della chat/).textContent).toBe("Tutti i documenti");

    await act(async () => { button(/Gestisci documenti/).click(); });
    expect(store.getState().activeView).toBe("documents");
  });

  it("l'interruttore «Documento intero» è acceso di default, si spegne e resta nelle impostazioni", async () => {
    const store = await freshStore();
    routes["GET /documents"] = () => ({ body: [doc()] });
    const { default: Picker } = await import("@/components/chat/DocumentPicker");
    await mount(<Picker />);
    await tick(100);
    await act(async () => { button(/Documenti della chat/).click(); });
    await tick(250);
    const sw = host!.querySelector('[role="switch"][aria-label^="Leggi il documento intero"]') as HTMLButtonElement;
    expect(sw.getAttribute("aria-checked")).toBe("true");
    await act(async () => { sw.click(); });
    expect(store.getState().settings.fullDocumentAuto).toBe(false);
    expect(sw.getAttribute("aria-checked")).toBe("false");
    expect(JSON.parse(localStorage.getItem("jarvis-store")!).state.settings.fullDocumentAuto).toBe(false);
  });

  it("con la libreria vuota invita a caricare i documenti", async () => {
    await freshStore();
    routes["GET /documents"] = () => ({ body: [] });
    const { default: Picker } = await import("@/components/chat/DocumentPicker");
    await mount(<Picker />);
    await tick(100);
    await act(async () => { button(/Documenti della chat/).click(); });
    await tick(250);
    expect(host!.textContent).toContain("Non hai ancora documenti");
  });

  it("un id rimasto di un documento cancellato non gonfia il contatore", async () => {
    const store = await freshStore();
    routes["GET /documents"] = () => ({ body: [doc()] });
    store.getState().setSelectedDocIds(["d1", "fantasma"]);
    const { default: Picker } = await import("@/components/chat/DocumentPicker");
    await mount(<Picker />);
    await tick(150);
    expect(button(/Documenti della chat/).textContent).toBe("1 documento");
  });
});

// ---------------------------------------------------------------------------
describe("barra laterale e cambio sezione", () => {
  async function openSidebar(width: number) {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: width });
    const store = await freshStore({ token: "t", username: "u", sidebarOpen: true });
    store.getState().setSidebarOpen(true);
    const { default: Sidebar } = await import("@/components/sidebar/Sidebar");
    await mount(<Sidebar onNewChat={() => {}} />);
    await tick(100);
    return store;
  }
  const navButton = (label: RegExp) =>
    Array.from(host!.querySelectorAll("nav button")).find((b) => label.test(b.textContent ?? "")) as HTMLButtonElement;

  it("su desktop cambiare sezione non chiude la barra laterale", async () => {
    const store = await openSidebar(1280);
    await act(async () => { navButton(/Documenti/).click(); });
    expect(store.getState().activeView).toBe("documents");
    expect(store.getState().sidebarOpen).toBe(true);
    await act(async () => { navButton(/Chat/).click(); });
    expect(store.getState().sidebarOpen).toBe(true);
  });

  it("su desktop una barra chiusa resta chiusa", async () => {
    const store = await openSidebar(1280);
    store.getState().setSidebarOpen(false);
    await act(async () => { navButton(/Documenti/).click(); });
    expect(store.getState().sidebarOpen).toBe(false);
  });

  it("su mobile la barra copre la pagina: dopo la scelta si chiude", async () => {
    const store = await openSidebar(500);
    await act(async () => { navButton(/Documenti/).click(); });
    expect(store.getState().activeView).toBe("documents");
    expect(store.getState().sidebarOpen).toBe(false);
  });
});

// ---------------------------------------------------------------------------
describe("avvio dopo un refresh", () => {
  it("la pagina legge lo stato salvato al momento dell'avvio: rinnova il token e non mostra l'onboarding", async () => {
    const store = await freshStore({ token: "vecchio", username: "u", settings: { onboardingCompleted: true } });
    routes["POST /auth/refresh"] = () => ({ body: { access_token: "nuovo", token_type: "bearer" } });
    routes["GET /chats"] = () => ({ body: [] });
    const { default: Home } = await import("@/app/page");
    await mount(<Home />);
    await tick(300);
    expect(callsTo("POST /auth/refresh").length).toBe(1);
    expect(store.getState().token).toBe("nuovo");
    expect(host!.textContent).not.toContain("Benvenuto");
  });

  it("con un token ma senza il flag dell'onboarding rinnova il token e ricorda che l'onboarding è fatto", async () => {
    const store = await freshStore({ token: "vecchio", username: "u" });
    routes["POST /auth/refresh"] = () => ({ body: { access_token: "nuovo", token_type: "bearer" } });
    routes["GET /chats"] = () => ({ body: [] });
    const { default: Home } = await import("@/app/page");
    await mount(<Home />);
    await tick(300);
    expect(callsTo("POST /auth/refresh").length).toBe(1);
    expect(store.getState().settings.onboardingCompleted).toBe(true);
  });


  it("con un token salvato non si torna all'onboarding, anche se il flag non è stato salvato", async () => {
    const { startupState } = await import("@/lib/startup");
    expect(startupState(false, "tok")).toBe("refresh");
    expect(startupState(true, "tok")).toBe("refresh");
    expect(startupState(true, null)).toBe("login");
    expect(startupState(false, null)).toBe("onboarding");
    expect(startupState(false, "")).toBe("onboarding");
  });
});

// ---------------------------------------------------------------------------
describe("utilità", () => {
  it("formati e ricerca", async () => {
    const m = await import("@/lib/documents");
    expect(m.formatBytes(512)).toBe("512 B");
    expect(m.formatBytes(2048)).toBe("2 KB");
    expect(m.formatBytes(2_621_440)).toBe("2,5 MB");
    expect(m.formatBytes(NaN)).toBe("—");
    expect(m.docMetaLine({ corso: "A", professore: null, anno: "2024", argomento: null })).toBe("A · 2024");
    expect(m.matchesQuery(doc() as any, "  rossi ")).toBe(true);
    expect(m.matchesQuery(doc() as any, "chimica")).toBe(false);
    expect(m.matchesQuery(doc() as any, "")).toBe(true);
  });
});
