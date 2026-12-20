import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const doc = (over: Record<string, unknown> = {}) => ({
  id: "d1", filename: "analisi.pdf", file_size: 2_500_000, mime_type: "application/pdf", doc_type: "appunti",
  corso: "Analisi 1", professore: "Rossi", anno: "2024", argomento: "Derivate", status: "indexed",
  status_detail: null, page_count: 12, chunk_count: 40, embedding_model: "m", created_at: "2026-10-01T10:00:00",
  ...over,
});
const file = (name: string) => ({ name }) as File;

let root: Root | null = null;
let host: HTMLDivElement | null = null;
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}
beforeEach(() => { vi.resetModules(); });
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
});

async function renderCard(d: object, progress?: { percent: number; message: string; stage?: string }) {
  const { default: DocumentCard } = await import("@/components/documents/DocumentCard");
  const noop = () => {};
  await mount(
    <ul>
      <DocumentCard
        doc={d as any} progress={progress} inUse={false} onToggleUse={noop} onReindex={noop} onDelete={noop}
        onAnalyze={noop} onOpenAnalysis={noop} onDismissAnalysisError={noop} onCancelAnalysis={noop}
      />
    </ul>
  );
}

describe("formati e utilità OCR", () => {
  it("le immagini sono formati supportati", async () => {
    const m = await import("@/lib/documents");
    for (const n of ["a.png", "b.JPG", "c.jpeg", "d.webp", "e.pdf"]) expect(m.isSupportedFile(file(n))).toBe(true);
    for (const n of ["f.gif", "g.exe", "h.doc"]) expect(m.isSupportedFile(file(n))).toBe(false);
    expect(m.UPLOAD_ACCEPT).toContain(".png");
    expect(m.UPLOAD_ACCEPT).toContain(".webp");
    const { accepted, message } = m.splitSupported([file("a.png"), file("b.zip")]);
    expect(accepted.map((f) => f.name)).toEqual(["a.png"]);
    expect(message).toContain("1 file ignorato");
    expect(message).toContain("immagini");
  });

  it("riconosce i documenti immagine", async () => {
    const { isImageDoc } = await import("@/lib/documents");
    expect(isImageDoc({ filename: "foto.jpg", mime_type: "image/jpeg" })).toBe(true);
    expect(isImageDoc({ filename: "foto.PNG", mime_type: "" })).toBe(true);
    expect(isImageDoc({ filename: "a.pdf", mime_type: "application/pdf" })).toBe(false);
  });

  it("spiegazioni dei badge solo per gli stati problematici", async () => {
    const { statusHelp } = await import("@/lib/documents");
    expect(statusHelp("ocr_error")).toContain("OCR");
    expect(statusHelp("corrupted")).toContain("danneggiato");
    expect(statusHelp("failed")).toContain("Reindicizza");
    expect(statusHelp("stale")).toContain("reindicizza");
    expect(statusHelp("indexed")).toBeNull();
    expect(statusHelp("processing")).toBeNull();
  });

  it("gli stage del backend corrispondono alle quattro fasi", async () => {
    const { ingestStepIndex, INGEST_STEPS } = await import("@/lib/documents");
    expect(INGEST_STEPS.map((s) => s.label)).toEqual(["Analisi", "Estrazione", "Embedding", "Qdrant"]);
    expect(["queued", "analyzing"].map(ingestStepIndex)).toEqual([0, 0]);
    expect(["ocr", "images", "extracting"].map(ingestStepIndex)).toEqual([1, 1, 1]);
    expect(ingestStepIndex("embedding")).toBe(2);
    expect(ingestStepIndex("indexing")).toBe(3);
    expect(ingestStepIndex("boh")).toBe(-1);
    expect(ingestStepIndex(undefined)).toBe(-1);
  });
});

describe("badge di errore con tooltip", () => {
  it("Errore OCR: il badge è descritto da un tooltip esplicativo", async () => {
    await renderCard(doc({ status: "ocr_error", status_detail: "Tesseract non è installato." }));
    expect(host!.textContent).toContain("Errore OCR");
    const tip = host!.querySelector('[role="tooltip"]') as HTMLElement;
    expect(tip.textContent).toContain("OCR");
    const pill = host!.querySelector(`[aria-describedby="${tip.id}"]`) as HTMLElement;
    expect(pill.textContent).toContain("Errore OCR");
    expect(pill.tabIndex).toBe(0); // raggiungibile da tastiera
    expect(host!.textContent).toContain("Tesseract non è installato."); // il dettaglio resta visibile
  });

  it("File corrotto: tooltip dedicato", async () => {
    await renderCard(doc({ status: "corrupted", status_detail: "Il PDF è protetto da password." }));
    const tip = host!.querySelector('[role="tooltip"]') as HTMLElement;
    expect(host!.textContent).toContain("File corrotto");
    expect(tip.textContent).toContain("protetto da password");
  });

  it("indicizzato: nessun tooltip", async () => {
    await renderCard(doc());
    expect(host!.querySelector('[role="tooltip"]')).toBeNull();
  });
});

describe("avanzamento dell'elaborazione", () => {
  it("mostra le fasi e il messaggio OCR", async () => {
    await renderCard(doc({ status: "processing" }), { percent: 14, message: "OCR pagina 3/10…", stage: "ocr" });
    const steps = Array.from(host!.querySelectorAll('ol[aria-label="Fasi dell\'elaborazione"] li'));
    expect(steps.map((s) => s.textContent?.replace("→", "").trim())).toEqual(["Analisi", "Estrazione", "Embedding", "Qdrant"]);
    expect(steps.filter((s) => s.getAttribute("aria-current") === "step").map((s) => s.textContent)).toEqual(["→Estrazione"]);
    expect(host!.textContent).toContain("OCR pagina 3/10…");
    expect(host!.querySelector('[role="progressbar"]')!.getAttribute("aria-valuenow")).toBe("14");
  });

  it("senza stage noto non mostra le fasi ma solo il messaggio", async () => {
    await renderCard(doc({ status: "processing" }), { percent: 3, message: "In coda…" });
    expect(host!.querySelector('ol[aria-label="Fasi dell\'elaborazione"]')).toBeNull();
    expect(host!.textContent).toContain("In coda…");
  });

  it("lo store conserva lo stage", async () => {
    const { useJarvisStore } = await import("@/store");
    useJarvisStore.getState().setDocProgress("d1", { percent: 30, message: "Calcolo embedding…", stage: "embedding" });
    expect(useJarvisStore.getState().docProgress["d1"].stage).toBe("embedding");
    useJarvisStore.getState().setDocProgress("d1", null);
    expect(useJarvisStore.getState().docProgress["d1"]).toBeUndefined();
  });
});

describe("modale di caricamento", () => {
  it("accetta immagini e chiama il tipo «Tipo documento»", async () => {
    const { default: UploadModal } = await import("@/components/documents/UploadModal");
    await mount(<UploadModal open onClose={() => {}} onSubmit={() => {}} />);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input.accept).toContain(".png");
    expect(input.accept).toContain(".jpg");
    expect(document.body.textContent).toContain("immagini");
    expect(document.body.textContent).toContain("Tipo documento");
  });
});
