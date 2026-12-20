// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { applyAguiEvent, newRun, type GeneratedFile } from "@/lib/agui";
import { agentOf } from "@/lib/activity";

vi.mock("@/lib/api", () => ({
  apiFetchFile: vi.fn(),
}));
import { apiFetchFile } from "@/lib/api";
import GeneratedFileCard, { formatSize } from "./GeneratedFileCard";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const FILE: GeneratedFile = { id: "a".repeat(32), name: "relazione.pdf", mime: "application/pdf", size: 2048, kind: "file", created: 1, expires: Math.floor(Date.now() / 1000) + 3 * 86400 };

let host: HTMLElement;
let root: Root;
const mount = async (file: GeneratedFile) => { await act(async () => { root.render(<GeneratedFileCard file={file} />); }); };
const $ = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;

beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  (URL as unknown as { createObjectURL: () => string }).createObjectURL = () => "blob:x";
  (URL as unknown as { revokeObjectURL: () => void }).revokeObjectURL = () => {};
  vi.mocked(apiFetchFile).mockReset();
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

describe("GeneratedFileCard", () => {
  it("mostra nome, peso e scadenza e scarica con il token", async () => {
    vi.mocked(apiFetchFile).mockResolvedValue(new Blob(["x"]));
    await mount(FILE);
    expect(host.textContent).toContain("relazione.pdf");
    expect(host.textContent).toContain("2.0 KB");
    expect(host.textContent).toContain("ancora 3 giorni");
    await act(async () => { (host.querySelector("button") as HTMLButtonElement).click(); });
    expect(apiFetchFile).toHaveBeenCalledWith(FILE.id);
    expect($("generated-file-error")).toBeNull();
  });

  it("un file scaduto mostra l'errore senza rompere nulla", async () => {
    vi.mocked(apiFetchFile).mockRejectedValue(new Error("File scaduto o non più disponibile."));
    await mount(FILE);
    await act(async () => { (host.querySelector("button") as HTMLButtonElement).click(); });
    expect($("generated-file-error")?.textContent).toContain("scaduto");
  });

  it("le immagini mostrano l'anteprima", async () => {
    vi.mocked(apiFetchFile).mockResolvedValue(new Blob(["png"]));
    await mount({ ...FILE, name: "gatto.png", kind: "image", mime: "image/png" });
    expect($("generated-image")).not.toBeNull();
  });
});

describe("evento file", () => {
  it("entra nello stato dell'esecuzione e conta come attività da conservare", () => {
    let run = newRun({ event: "run_started", run_id: "r1", model: "m", max_steps: 3, tools: [] } as never);
    run = applyAguiEvent(run, { event: "file", action_id: "a1", file: { id: "f1", name: "x.zip", mime: "application/zip", size: 10, kind: "file", created: 1, expires: 2 } } as never)!;
    expect(run.files).toHaveLength(1);
    expect(run.files[0].file.name).toBe("x.zip");
    expect(agentOf(run)).toBeDefined();
    run = applyAguiEvent(run, { event: "file", action_id: "a1", file: {} } as never)!;
    expect(run.files).toHaveLength(1);
  });
  it("formatSize", () => {
    expect(formatSize(500)).toBe("500 B");
    expect(formatSize(5 * 1024 * 1024)).toBe("5.0 MB");
  });
});
