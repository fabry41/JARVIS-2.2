// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import MapModal from "./MapModal";
import type { DocumentItem } from "@/types";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const btn = (text: string) =>
  Array.from(document.body.querySelectorAll("button")).find((b) => b.textContent?.includes(text)) as HTMLButtonElement;

const DOC = { id: "d1", filename: "Libro.pdf", has_analysis: true, analysis_at: "t1" } as unknown as DocumentItem;
let host: HTMLElement;
let root: Root;
const onClose = vi.fn();
const onRegenerate = vi.fn();
const onDelete = vi.fn();
const loadMap = vi.fn();

beforeEach(() => {
  [onClose, onRegenerate, onDelete, loadMap].forEach((f) => f.mockReset());
  loadMap.mockResolvedValue({ document_id: "d1", analysis: "## Indice\n- Capitolo 1 (p. 3)", model: "m", analyzed_at: null });
  onDelete.mockResolvedValue(undefined);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(() => { act(() => root.unmount()); host.remove(); });

const mount = async () => {
  await act(async () => {
    root.render(<MapModal doc={DOC} onClose={onClose} loadMap={loadMap} onRegenerate={onRegenerate} onDelete={onDelete} />);
  });
  await flush();
};

describe("MapModal", () => {
  it("carica e mostra la Mappa salvata", async () => {
    await mount();
    expect(loadMap).toHaveBeenCalledWith("d1");
    expect(document.body.textContent).toContain("Mappa del documento");
    expect(document.body.textContent).toContain("Capitolo 1");
  });
  it("mostra la copertura (pagine lette e saltate) o «non registrata»", async () => {
    loadMap.mockResolvedValue({ document_id: "d1", analysis: "## Indice", model: "m", analyzed_at: null,
      coverage: { pages_total: 10, pages_read: 7, pages_skipped: 3, skipped_ranges: "4–5, 9", chunks_read: 7, chunks_total: 7, truncated: false } });
    await mount();
    const box = document.body.querySelector('[data-testid="map-coverage"]')!.textContent!;
    expect(box).toContain("7 di 10 pagine lette");
    expect(box).toContain("4–5, 9");
  });
  it("senza copertura registrata lo dice", async () => {
    await mount();
    expect(document.body.querySelector('[data-testid="map-coverage"]')!.textContent).toContain("non registrata");
  });
  it("«Elimina Mappa» chiama onDelete e chiude", async () => {
    await mount();
    await act(async () => { btn("Elimina Mappa").click(); });
    await flush();
    expect(onDelete).toHaveBeenCalledWith(DOC);
    expect(onClose).toHaveBeenCalled();
  });
  it("se l'eliminazione fallisce mostra l'errore e non chiude", async () => {
    onDelete.mockRejectedValue(new Error("Mappa in corso"));
    await mount();
    await act(async () => { btn("Elimina Mappa").click(); });
    await flush();
    expect(document.body.textContent).toContain("Mappa in corso");
    expect(onClose).not.toHaveBeenCalled();
  });
  it("«Rigenera» chiude e apre Approfondisci", async () => {
    await mount();
    await act(async () => { btn("Rigenera").click(); });
    expect(onClose).toHaveBeenCalled();
    expect(onRegenerate).toHaveBeenCalledWith(DOC);
  });
});
