import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

// ---------------------------------------------------------------------------
// Backend finto: ogni rotta è "METODO /percorso". Una risposta può essere JSON oppure uno stream SSE.
// ---------------------------------------------------------------------------
type Reply = { status?: number; body?: unknown; sse?: object[] };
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
    const text = (reply.sse ?? []).map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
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

const newDoc = (id: string, filename: string) => ({
  id, filename, file_size: 100, mime_type: "text/plain", doc_type: "altro", corso: null, professore: null, anno: null,
  argomento: null, status: "indexed", status_detail: null, page_count: 1, chunk_count: 1, embedding_model: "m",
  created_at: "2026-10-01T10:00:00", has_analysis: false, analysis_model: null, analysis_at: null,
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
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  vi.unstubAllGlobals();
});

const SETTINGS = { omnirouteUrl: "", omnirouteApiKey: "", systemPrompt: "", selectedModel: "Ultimate-code", onboardingCompleted: true };

async function openComposer(activeChatId: string | null = null) {
  localStorage.setItem("jarvis-store", JSON.stringify({ state: { token: "t", username: "u", settings: SETTINGS, activeChatId }, version: 0 }));
  const store = (await import("@/store")).useJarvisStore;
  routes["GET /documents"] = () => ({ body: [] });
  const { default: ChatInput } = await import("@/components/chat/ChatInput");
  await mount(<ChatInput onSend={() => {}} onStop={() => {}} />);
  await tick(100);
  return store;
}

async function pick(...files: File[]) {
  const input = host!.querySelector('input[type="file"]') as HTMLInputElement;
  Object.defineProperty(input, "files", { value: files, configurable: true });
  await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
  await tick(200);
}
const file = (name: string) => new File(["contenuto"], name);
const uploadRoute = (id: string, filename: string) => () => ({
  sse: [
    { event: "document_created", document: { ...newDoc(id, filename), status: "processing" } },
    { event: "progress", document_id: id, stage: "embedding", message: "…", percent: 50 },
    { event: "done", document_id: id, document: newDoc(id, filename) },
  ],
});

describe("graffetta della chat", () => {
  it("accetta più file e solo i formati supportati", async () => {
    await openComposer();
    const input = host!.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input.multiple).toBe(true);
    for (const ext of [".pdf", ".docx", ".txt", ".md"]) expect(input.accept).toContain(ext);
  });

  it("carica i file e li sceglie per la chat (chat nuova: selezione locale)", async () => {
    let n = 0;
    routes["POST /upload"] = () => { n += 1; return uploadRoute(`d${n}`, n === 1 ? "a.txt" : "b.docx")(); };
    const store = await openComposer();
    await pick(file("a.txt"), file("b.docx"));
    expect(callsTo("POST /upload")).toHaveLength(2);
    expect(store.getState().selectedDocIds).toEqual(["d1", "d2"]);
    expect(callsTo("PUT /chats/c1/documents")).toHaveLength(0);
    expect(store.getState().docsNotice?.message).toContain("2 file pronti");
  });

  it("in una chat esistente salva la scelta sul server", async () => {
    routes["POST /upload"] = uploadRoute("d1", "a.md");
    routes["PUT /chats/c1/documents"] = (init) => ({ body: { chat_id: "c1", doc_ids: JSON.parse(init!.body as string).doc_ids } });
    const store = await openComposer("c1");
    await pick(file("a.md"));
    expect(bodyOf(callsTo("PUT /chats/c1/documents")[0])).toEqual({ doc_ids: ["d1"] });
    expect(store.getState().selectedDocIds).toEqual(["d1"]);
  });

  it("ignora i formati non supportati e lo dice", async () => {
    const store = await openComposer();
    await pick(file("foto.gif"));
    expect(callsTo("POST /upload")).toHaveLength(0);
    expect(store.getState().docsNotice?.kind).toBe("error");
    expect(store.getState().docsNotice?.message).toContain("1 file ignorato");
  });

  it("segnala nella chat un caricamento fallito (es. duplicato)", async () => {
    routes["POST /upload"] = () => ({ status: 409, body: { message: "'a.txt' è già stato caricato." } });
    const store = await openComposer();
    await pick(file("a.txt"));
    expect(store.getState().selectedDocIds).toEqual([]);
    expect(store.getState().docsNotice?.kind).toBe("error");
    expect(store.getState().docsNotice?.message).toContain("già stato caricato");
    expect(store.getState().uploads).toEqual([]);
  });
});

describe("funzioni di supporto", () => {
  it("splitSupported divide e conta", async () => {
    const { splitSupported, isSupportedFile } = await import("@/lib/documents");
    const { accepted, message } = splitSupported([file("a.PDF"), file("b.docx"), file("c.exe"), file("d.zip")]);
    expect(accepted.map((f) => f.name)).toEqual(["a.PDF", "b.docx"]);
    expect(message).toContain("2 file ignorati");
    expect(isSupportedFile(file("note.md"))).toBe(true);
    expect(isSupportedFile(file("note.doc"))).toBe(false);
  });
});
