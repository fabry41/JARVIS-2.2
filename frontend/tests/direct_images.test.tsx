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
const COMPLETIONS = "POST /chat/completions";
const okStream = () => ({ sse: [{ event: "session_ready", chat_id: "c1" }, { choices: [{ delta: { content: "ok" } }] }, "[DONE]" as const] });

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
  (URL as any).createObjectURL = vi.fn(() => "blob:p");
  (URL as any).revokeObjectURL = vi.fn();
});
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  document.body.innerHTML = "";
  document.body.style.overflow = "";
  vi.unstubAllGlobals();
});

const SETTINGS = { omnirouteUrl: "", omnirouteApiKey: "", systemPrompt: "", selectedModel: "Ultimate-code", onboardingCompleted: true };
async function freshStore(extra: Record<string, unknown> = {}) {
  localStorage.setItem("jarvis-store", JSON.stringify({ state: { token: "t", username: "u", settings: SETTINGS, activeChatId: null, ...extra }, version: 0 }));
  // Questi test verificano la chat classica (/chat/completions): la modalità agente ha i suoi test in agui.test.tsx.
  const st = (await import("@/store")).useJarvisStore;
  st.getState().updateSettings({ agentMode: false });
  return st;
}
const msg = (id: string, role: "user" | "assistant", content: string, extra: Record<string, unknown> = {}) =>
  ({ id, role, content, created_at: "2026-10-01T10:00:00", ...extra });

async function useHook<T>(importer: () => Promise<{ hook: () => T }>) {
  const { hook } = await importer();
  const ref: { current: T } = { current: undefined as T };
  function Harness() { ref.current = hook(); return null; }
  await mount(<Harness />);
  return ref;
}

const DATA_URL = "data:image/jpeg;base64,AAAA";

// ------------------------------------------------------------------ cronologia (correzione del duplicato)

describe("sendMessage: la cronologia non viene duplicata", () => {
  it("chat già esistente: parte solo il nuovo messaggio (la cronologia la ricostruisce il backend)", async () => {
    const store = await freshStore({ activeChatId: "c1" });
    routes[COMPLETIONS] = okStream;
    store.getState().setMessages([msg("1", "user", "u1"), msg("2", "assistant", "a1")] as any);
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.sendMessage("u2"); });
    await tick(100);
    const body = bodyOf(callsTo(COMPLETIONS)[0]);
    expect(body.chat_id).toBe("c1");
    expect(body.messages).toEqual([{ role: "user", content: "u2" }]);
    // la schermata invece mostra tutta la conversazione
    expect(store.getState().messages.map((m) => m.content).slice(0, 3)).toEqual(["u1", "a1", "u2"]);
  });

  it("chat nuova (senza id): si manda quello che c'è già in schermata più il nuovo messaggio", async () => {
    const store = await freshStore();
    routes[COMPLETIONS] = okStream;
    store.getState().setMessages([msg("1", "user", "u1"), msg("2", "assistant", "a1")] as any);
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.sendMessage("u2"); });
    await tick(100);
    expect(bodyOf(callsTo(COMPLETIONS)[0]).messages.map((m: any) => m.content)).toEqual(["u1", "a1", "u2"]);
    expect(bodyOf(callsTo(COMPLETIONS)[0]).chat_id).toBeUndefined();
  });
});

// ------------------------------------------------------------------ invio con immagini

describe("sendMessage con immagini", () => {
  it("manda le immagini e il modello scelto; il messaggio locale le mostra", async () => {
    const store = await freshStore({ activeChatId: "c1" });
    routes[COMPLETIONS] = okStream;
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.sendMessage("cos'è?", { images: [DATA_URL] }); });
    await tick(100);
    const body = bodyOf(callsTo(COMPLETIONS)[0]);
    expect(body.images).toEqual([DATA_URL]);
    expect(body.model).toBe("Ultimate-code");
    expect(body.messages).toEqual([{ role: "user", content: "cos'è?" }]);
    const first = store.getState().messages.find((m) => m.role === "user")!;
    expect(first.images).toEqual([DATA_URL]);
  });

  it("modello diverso nelle opzioni: vince su quello della chat", async () => {
    await freshStore({ activeChatId: "c1" });
    routes[COMPLETIONS] = okStream;
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.sendMessage("guarda", { images: [DATA_URL], model: "jarvis-vision-router" }); });
    await tick(100);
    expect(bodyOf(callsTo(COMPLETIONS)[0]).model).toBe("jarvis-vision-router");
  });

  it("solo immagine, senza testo: parte «Descrivi l'immagine.» come nel backend", async () => {
    const store = await freshStore({ activeChatId: "c1" });
    routes[COMPLETIONS] = okStream;
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.sendMessage("   ", { images: [DATA_URL] }); });
    await tick(100);
    expect(bodyOf(callsTo(COMPLETIONS)[0]).messages).toEqual([{ role: "user", content: "Descrivi l'immagine." }]);
    expect(store.getState().messages.find((m) => m.role === "user")!.content).toBe("Descrivi l'immagine.");
  });

  it("senza testo e senza immagini non parte nulla; senza immagini il campo non c'è", async () => {
    await freshStore({ activeChatId: "c1" });
    routes[COMPLETIONS] = okStream;
    const chat = await useHook(async () => ({ hook: (await import("@/hooks/useChat")).useChat }));
    await act(async () => { await chat.current.sendMessage("  "); });
    expect(callsTo(COMPLETIONS)).toHaveLength(0);
    await act(async () => { await chat.current.sendMessage("ciao"); });
    await tick(100);
    expect("images" in bodyOf(callsTo(COMPLETIONS)[0])).toBe(false);
  });
});

// ------------------------------------------------------------------ prepareChatImage

describe("prepareChatImage", () => {
  const fileOf = (name: string, size?: number) => {
    const f = new File(["x"], name, { type: "image/png" });
    if (size !== undefined) Object.defineProperty(f, "size", { value: size });
    return f;
  };
  function stubCanvas(width: number, height: number) {
    const seen: { w: number; h: number }[] = [];
    const ctx = { fillStyle: "", fillRect: vi.fn(), drawImage: vi.fn() };
    vi.stubGlobal("createImageBitmap", vi.fn(async () => ({ width, height, close: vi.fn() })));
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
      seen.push({ w: this.width, h: this.height });
      return ctx as any;
    } as any);
    vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(function (cb: BlobCallback) {
      cb(new Blob(["jpg"], { type: "image/jpeg" }));
    } as any);
    return { seen, ctx };
  }
  afterEach(() => vi.restoreAllMocks());

  it("ridimensiona al lato massimo mantenendo le proporzioni e restituisce un data-URI JPEG", async () => {
    const { seen, ctx } = stubCanvas(3200, 1600);
    const { prepareChatImage } = await import("@/lib/images");
    const out = await prepareChatImage(fileOf("a.png"));
    expect(out.startsWith("data:image/jpeg")).toBe(true);
    expect(seen.at(-1)).toEqual({ w: 1600, h: 800 });
    expect(ctx.fillRect).toHaveBeenCalled(); // sfondo bianco sotto le trasparenze
  });

  it("non ingrandisce le immagini piccole", async () => {
    const { seen } = stubCanvas(400, 300);
    const { prepareChatImage } = await import("@/lib/images");
    await prepareChatImage(fileOf("a.png"));
    expect(seen.at(-1)).toEqual({ w: 400, h: 300 });
  });

  it("senza decodifica nel browser: usa il file com'è se è piccolo", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn(async () => { throw new Error("no"); }));
    const { prepareChatImage } = await import("@/lib/images");
    const out = await prepareChatImage(fileOf("a.png"));
    expect(out.startsWith("data:image/png;base64,")).toBe(true);
  });

  it("senza decodifica e troppo grande: errore in italiano con il nome del file", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn(async () => { throw new Error("no"); }));
    const { prepareChatImage, ImagePrepareError } = await import("@/lib/images");
    const err = await prepareChatImage(fileOf("enorme.png", 20 * 1024 * 1024)).catch((e) => e);
    expect(err).toBeInstanceOf(ImagePrepareError);
    expect(err.message).toContain("enorme.png");
    expect(err.message).toContain("troppo grande");
  });
});

// ------------------------------------------------------------------ composer: «Mostra l'immagine al modello»

describe("composer: modalità «Mostra l'immagine al modello»", () => {
  async function openComposer(onSend: (t: string, o?: any) => void) {
    const store = await freshStore();
    routes["GET /documents"] = () => ({ body: [] });
    const { default: ChatInput } = await import("@/components/chat/ChatInput");
    await mount(<ChatInput onSend={onSend} onStop={() => {}} />);
    await tick(100);
    return store;
  }
  async function pick(...files: File[]) {
    const input = host!.querySelector('input[type="file"]') as HTMLInputElement;
    Object.defineProperty(input, "files", { value: files, configurable: true });
    await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
    await tick(150);
  }
  const png = (name = "foto.png", size?: number) => {
    const f = new File(["x"], name, { type: "image/png" });
    if (size !== undefined) Object.defineProperty(f, "size", { value: size });
    return f;
  };
  const radio = (name: string, value?: string) =>
    host!.querySelector(`input[name="${name}"]${value ? `[value="${value}"]` : ""}`) as HTMLInputElement;
  async function chooseDirect() { await act(async () => { radio("attach-mode", "direct").click(); }); }
  async function type(text: string) {
    const ta = host!.querySelector("textarea") as HTMLTextAreaElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    await act(async () => { setter.call(ta, text); ta.dispatchEvent(new Event("input", { bubbles: true })); });
  }
  const send = async () => { await act(async () => { (host!.querySelector('button[aria-label="Invia"]') as HTMLButtonElement).click(); }); await tick(300); };
  const previews = () => host!.querySelectorAll('section[aria-label="Immagini allegate"] img').length;

  it("tre modalità, OCR locale di base; «direct» avvisa che l'immagine esce dal computer e spiega le domande successive", async () => {
    await openComposer(() => {});
    await pick(png());
    expect(["ocr", "vision", "direct"].map((v) => radio("attach-mode", v).checked)).toEqual([true, false, false]);
    expect(host!.querySelector('input[name="direct-target"]')).toBeNull();
    await chooseDirect();
    const text = host!.querySelector('section[aria-label="Immagini allegate"]')!.textContent!;
    expect(text).toContain("foto e disegni");
    expect(text).toContain("Le domande successive vedranno l'immagine solo con lo stesso modello");
    expect(host!.querySelector('section[aria-label="Immagini allegate"] [role="note"]')!.textContent).toContain("cloud");
    expect(radio("direct-target").parentElement!.textContent).toContain("Ultimate-code");
  });

  it("invio: nessun caricamento come documento; onSend riceve testo e immagini data-URI; anteprime e campo si svuotano", async () => {
    const onSend = vi.fn();
    await openComposer(onSend);
    await pick(png("a.png"), png("b.png"));
    await chooseDirect();
    await type("che cos'è?");
    await send();
    expect(callsTo("POST /upload")).toHaveLength(0);
    expect(callsTo("POST /upload/vision")).toHaveLength(0);
    expect(onSend).toHaveBeenCalledTimes(1);
    const [text, options] = onSend.mock.calls[0];
    expect(text).toBe("che cos'è?");
    expect(options.images).toHaveLength(2);
    expect(options.images.every((s: string) => s.startsWith("data:image/"))).toBe(true);
    expect(options.model).toBeUndefined(); // modello della chat
    await tick(500); // l'uscita animata delle miniature
    expect(previews()).toBe(0);
    expect((host!.querySelector("textarea") as HTMLTextAreaElement).value).toBe("");
  });

  it("senza testo l'invio funziona lo stesso (testo vuoto + immagini)", async () => {
    const onSend = vi.fn();
    await openComposer(onSend);
    await pick(png());
    await chooseDirect();
    await send();
    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend.mock.calls[0][0]).toBe("");
    expect(onSend.mock.calls[0][1].images).toHaveLength(1);
  });

  it("scegliendo jarvis-vision-router il modello viaggia nelle opzioni", async () => {
    const onSend = vi.fn();
    await openComposer(onSend);
    await pick(png());
    await chooseDirect();
    const targets = host!.querySelectorAll('input[name="direct-target"]');
    await act(async () => { (targets[1] as HTMLInputElement).click(); });
    await send();
    expect(onSend.mock.calls[0][1].model).toBe("jarvis-vision-router");
  });

  it("immagine non preparabile: avviso d'errore, l'anteprima e il testo restano, nulla parte", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn(async () => { throw new Error("no"); }));
    const onSend = vi.fn();
    const store = await openComposer(onSend);
    await pick(png("enorme.png", 30 * 1024 * 1024));
    await chooseDirect();
    await type("guarda");
    await send();
    expect(onSend).not.toHaveBeenCalled();
    expect(store.getState().docsNotice?.kind).toBe("error");
    expect(store.getState().docsNotice?.message).toContain("enorme.png");
    expect(previews()).toBe(1);
    expect((host!.querySelector("textarea") as HTMLTextAreaElement).value).toBe("guarda");
    expect((host!.querySelector("textarea") as HTMLTextAreaElement).disabled).toBe(false);
  });

  it("modalità OCR: il comportamento di prima non cambia (carica come documento, onSend senza immagini)", async () => {
    const onSend = vi.fn();
    const doc = (status: string) => ({
      id: "d1", filename: "foto.png", file_size: 1, mime_type: "image/png", doc_type: "altro", corso: null, professore: null,
      anno: null, argomento: null, status, status_detail: null, page_count: 1, chunk_count: 1, embedding_model: "m",
      ingest_mode: "standard", created_at: "2026-10-01T10:00:00", has_analysis: false, analysis_model: null, analysis_at: null,
    });
    routes["POST /upload"] = () => ({
      sse: [{ event: "document_created", document: doc("processing") }, { event: "done", document_id: "d1", document: doc("indexed") }],
    });
    await openComposer(onSend);
    await pick(png());
    await type("leggi");
    await send();
    expect(callsTo("POST /upload")).toHaveLength(1);
    expect(onSend).toHaveBeenCalledWith("leggi");
  });
});

// ------------------------------------------------------------------ bolla del messaggio + lightbox

describe("messaggio con immagini: miniature e lightbox", () => {
  const dialog = () => document.querySelector('[role="dialog"]') as HTMLElement | null;

  it("mostra le miniature e il testo; senza immagini non c'è l'elenco", async () => {
    const { default: MessageBubble } = await import("@/components/chat/MessageBubble");
    await mount(<MessageBubble message={msg("1", "user", "che cos'è?", { images: [DATA_URL, DATA_URL] }) as any} />);
    expect(host!.querySelectorAll('ul[aria-label="Immagini inviate"] img')).toHaveLength(2);
    expect(host!.textContent).toContain("che cos'è?");
    await act(async () => root!.unmount()); root = null; host!.remove();
    await mount(<MessageBubble message={msg("2", "user", "solo testo") as any} />);
    expect(host!.querySelector('ul[aria-label="Immagini inviate"]')).toBeNull();
  });

  it("un clic apre la lightbox con quell'immagine; Esc la chiude", async () => {
    const { default: MessageBubble } = await import("@/components/chat/MessageBubble");
    await mount(<MessageBubble message={msg("1", "user", "ciao", { images: ["data:image/jpeg;base64,AAAA", "data:image/jpeg;base64,BBBB"] }) as any} />);
    expect(dialog()).toBeNull();
    await act(async () => { (host!.querySelectorAll('ul[aria-label="Immagini inviate"] button')[1] as HTMLButtonElement).click(); });
    await tick(30);
    expect(dialog()).not.toBeNull();
    expect(dialog()!.querySelector("img")!.getAttribute("src")).toBe("data:image/jpeg;base64,BBBB");
    expect(dialog()!.getAttribute("aria-label")).toContain("Immagine 2 di 2");
    await act(async () => { document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); });
    await tick(30);
    expect(dialog()).toBeNull();
  });
});

describe("Lightbox", () => {
  const dialog = () => document.querySelector('[role="dialog"]') as HTMLElement;
  const btn = (label: string) => dialog().querySelector(`button[aria-label="${label}"]`) as HTMLButtonElement;
  const pct = () => dialog().querySelector('[aria-live="polite"]')!.textContent;
  const key = (k: string) => act(async () => { document.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true })); });

  async function open(onClose = vi.fn(), caption?: string) {
    const { default: Lightbox } = await import("@/components/ui/Lightbox");
    await mount(<Lightbox src={DATA_URL} alt="Pagina" caption={caption} onClose={onClose} />);
    await tick(30);
    return onClose;
  }

  it("è un dialogo modale con didascalia; il focus va su «Chiudi»; la pagina sotto non scorre e poi si ripristina", async () => {
    await open(vi.fn(), "dispensa.pdf · pagina 3");
    expect(dialog().getAttribute("aria-modal")).toBe("true");
    expect(dialog().getAttribute("aria-label")).toContain("dispensa.pdf · pagina 3");
    expect(document.activeElement).toBe(btn("Chiudi"));
    expect(document.body.style.overflow).toBe("hidden");
    await act(async () => root!.unmount()); root = null;
    expect(document.body.style.overflow).toBe("");
  });

  it("si chiude con Esc, con «Chiudi» e con il clic sullo sfondo, ma non con il clic sull'immagine", async () => {
    const onClose = await open();
    await act(async () => { dialog().querySelector("img")!.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(onClose).not.toHaveBeenCalled();
    await key("Escape");
    expect(onClose).toHaveBeenCalledTimes(1);
    await act(async () => { btn("Chiudi").click(); });
    expect(onClose).toHaveBeenCalledTimes(2);
    await act(async () => { dialog().dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it("zoom con i pulsanti: parte al 100%, non scende sotto e non supera il 400%", async () => {
    await open();
    expect(pct()).toBe("100%");
    expect(btn("Riduci zoom").disabled).toBe(true);
    expect(btn("Adatta alla finestra").disabled).toBe(true);
    await act(async () => { btn("Ingrandisci").click(); });
    expect(pct()).toBe("150%");
    expect(btn("Adatta alla finestra").disabled).toBe(false);
    for (let i = 0; i < 10; i++) await act(async () => { if (!btn("Ingrandisci").disabled) btn("Ingrandisci").click(); });
    expect(pct()).toBe("400%");
    expect(btn("Ingrandisci").disabled).toBe(true);
    await act(async () => { btn("Adatta alla finestra").click(); });
    expect(pct()).toBe("100%");
  });

  it("tastiera: + ingrandisce, - riduce, 0 riporta a «adatta»", async () => {
    await open();
    await key("+"); await key("+");
    expect(pct()).toBe("200%");
    await key("-");
    expect(pct()).toBe("150%");
    await key("0");
    expect(pct()).toBe("100%");
    await key("-");
    expect(pct()).toBe("100%");
  });

  it("doppio clic sull'immagine: alterna 100% e 200%", async () => {
    await open();
    const img = dialog().querySelector("img")!;
    await act(async () => { img.dispatchEvent(new MouseEvent("dblclick", { bubbles: true })); });
    expect(pct()).toBe("200%");
    await act(async () => { img.dispatchEvent(new MouseEvent("dblclick", { bubbles: true })); });
    expect(pct()).toBe("100%");
  });

  it("Tab non esce dalla finestra: dall'ultimo pulsante si torna al primo", async () => {
    await open();
    const buttons = Array.from(dialog().querySelectorAll("button:not([disabled])")) as HTMLButtonElement[];
    buttons[buttons.length - 1].focus();
    await act(async () => { document.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true })); });
    expect(document.activeElement).toBe(buttons[0]);
  });
});

// ------------------------------------------------------------------ rigenera / modifica mantengono le immagini

describe("rigenera e modifica", () => {
  it("«Rigenera» rimanda le immagini dell'ultimo messaggio dell'utente", async () => {
    const store = await freshStore({ activeChatId: "c1" });
    routes[COMPLETIONS] = okStream;
    store.getState().setMessages([msg("1", "user", "cos'è?", { images: [DATA_URL] }), msg("2", "assistant", "un gatto")] as any);
    const { default: ChatView } = await import("@/components/chat/ChatView");
    await mount(<ChatView />);
    await tick(100);
    const regen = host!.querySelector('button[aria-label="Rigenera risposta"]') as HTMLButtonElement;
    expect(regen).not.toBeNull();
    await act(async () => { regen.click(); });
    await tick(150);
    const body = bodyOf(callsTo(COMPLETIONS)[0]);
    expect(body.images).toEqual([DATA_URL]);
    expect(body.messages).toEqual([{ role: "user", content: "cos'è?" }]);
  });

  it("«Modifica» invia il testo nuovo con le stesse immagini", async () => {
    const store = await freshStore({ activeChatId: "c1" });
    routes[COMPLETIONS] = okStream;
    store.getState().setMessages([msg("1", "user", "cos'è?", { images: [DATA_URL] }), msg("2", "assistant", "un gatto")] as any);
    const { default: ChatView } = await import("@/components/chat/ChatView");
    await mount(<ChatView />);
    await tick(100);
    await act(async () => { (host!.querySelector('button[aria-label="Modifica"]') as HTMLButtonElement).click(); });
    const ta = host!.querySelector("textarea") as HTMLTextAreaElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    await act(async () => { setter.call(ta, "di che razza?"); ta.dispatchEvent(new Event("input", { bubbles: true })); });
    await act(async () => { (Array.from(host!.querySelectorAll("button")).find((b) => b.textContent === "Invia") as HTMLButtonElement).click(); });
    await tick(150);
    const body = bodyOf(callsTo(COMPLETIONS)[0]);
    expect(body.messages).toEqual([{ role: "user", content: "di che razza?" }]);
    expect(body.images).toEqual([DATA_URL]);
  });
});

// ------------------------------------------------------------------ testi

describe("testi per le immagini senza scritte", () => {
  it("il tooltip di Errore OCR rimanda a «Mostra l'immagine al modello»", async () => {
    const { statusHelp } = await import("@/lib/documents");
    expect(statusHelp("ocr_error")).toContain("Mostra l'immagine al modello");
    expect(statusHelp("ocr_error", "vision")).toContain("Mostra l'immagine al modello");
    expect(statusHelp("ocr_error", "vision")).toContain("OmniRoute");
  });
});
