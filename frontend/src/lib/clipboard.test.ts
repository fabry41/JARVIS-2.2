// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { copyText } from "./clipboard";

function setClipboard(value: unknown) {
  Object.defineProperty(navigator, "clipboard", { value, configurable: true });
}

describe("copyText", () => {
  afterEach(() => {
    setClipboard(undefined);
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("contesto sicuro: usa la Clipboard API", async () => {
    const writeText = vi.fn(async () => undefined);
    setClipboard({ writeText });
    expect(await copyText("ciao")).toBe(true);
    expect(writeText).toHaveBeenCalledWith("ciao");
  });

  it("http su IP (navigator.clipboard assente): ripiego con execCommand e il testo giusto selezionato", async () => {
    setClipboard(undefined);
    let copied = "";
    document.execCommand = vi.fn(() => {
      copied = (document.activeElement as HTMLTextAreaElement).value;
      return true;
    });
    expect(await copyText("testo da copiare")).toBe(true);
    expect(copied).toBe("testo da copiare");
    expect(document.querySelector("textarea")).toBeNull();            // campo temporaneo rimosso
  });

  it("Clipboard API che rifiuta (permesso negato): ripiego", async () => {
    setClipboard({ writeText: vi.fn(async () => { throw new DOMException("denied", "NotAllowedError"); }) });
    document.execCommand = vi.fn(() => true);
    expect(await copyText("x")).toBe(true);
    expect(document.execCommand).toHaveBeenCalledWith("copy");
  });

  it("se anche il ripiego fallisce restituisce false (mai una spunta falsa) e ripulisce il DOM", async () => {
    setClipboard(undefined);
    document.execCommand = vi.fn(() => false);
    expect(await copyText("x")).toBe(false);
    document.execCommand = vi.fn(() => { throw new Error("no"); });
    expect(await copyText("x")).toBe(false);
    expect(document.querySelector("textarea")).toBeNull();
  });

  it("ridà il focus all'elemento che lo aveva", async () => {
    setClipboard(undefined);
    document.execCommand = vi.fn(() => true);
    const input = document.createElement("input");
    document.body.appendChild(input);
    input.focus();
    await copyText("x");
    expect(document.activeElement).toBe(input);
  });
});
