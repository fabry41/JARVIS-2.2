// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SaveToolButton, { savableCommand, suggestName } from "./SaveToolButton";
import type { ActionState } from "@/lib/agui";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const action = (over: Partial<ActionState> = {}): ActionState => ({
  id: "a1", step: 1, tool: "host_terminal_run", category: "host_terminal", mayRequireApproval: true, status: "success",
  arguments: { language: "powershell", code: "docker ps", human_explanation: "Elenca i container" }, result: { exit_code: 0 }, ...over,
});

let host: HTMLElement; let root: Root; let sent: { url: string; body: string }[]; let fail: boolean;
const mount = async (a: ActionState) => { await act(async () => root.render(<SaveToolButton action={a} chatId="c1" />)); await flush(); };
const click = async (el: Element) => { await act(async () => { el.dispatchEvent(new MouseEvent("click", { bubbles: true })); }); await flush(); };
const q = (s: string) => host.querySelector<HTMLElement>(s);

beforeEach(() => {
  sent = []; fail = false;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    sent.push({ url: String(url), body: String(init?.body) });
    if (fail) return new Response(JSON.stringify({ detail: { code: "not_verified", message: "Comando mai eseguito qui." } }), { status: 400, headers: { "Content-Type": "application/json" } });
    return new Response(JSON.stringify({ saved: true, tool: { name: "docker_ps" } }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

describe("SaveToolButton", () => {
  it("compare solo per comandi del terminale riusciti", () => {
    expect(savableCommand(action())).toMatchObject({ kind: "host", code: "docker ps" });
    expect(savableCommand(action({ status: "failed" }))).toBeNull();
    expect(savableCommand(action({ result: { exit_code: 1 } }))).toBeNull();
    expect(savableCommand(action({ tool: "fs_read_file" }))).toBeNull();
    expect(savableCommand(action({ tool: "terminal_run" }))?.kind).toBe("sandbox");
  });
  it("propone un nome valido", () => {
    expect(suggestName("docker ps --format json")).toBe("docker_ps_format_json");
    expect(suggestName("1 2")).toMatch(/^[a-z][a-z0-9_]{2,39}$/);
  });
  it("salva con un clic e mostra la conferma", async () => {
    await mount(action());
    await click(q('[data-testid="save-tool-open"]')!);
    await click(q('[data-testid="save-tool-submit"]')!);
    expect(sent).toHaveLength(1);
    expect(sent[0].url).toMatch(/\/saved-tools$/);
    expect(JSON.parse(sent[0].body)).toMatchObject({ chat_id: "c1", kind: "host", body: "docker ps", description: "Elenca i container" });
    expect(q('[data-testid="save-tool-done"]')?.textContent).toContain("docker_ps");
  });
  it("mostra il motivo del rifiuto del backend", async () => {
    fail = true;
    await mount(action());
    await click(q('[data-testid="save-tool-open"]')!);
    await click(q('[data-testid="save-tool-submit"]')!);
    expect(q('[data-testid="save-tool-error"]')?.textContent).toContain("mai eseguito");
    expect(q('[data-testid="save-tool-done"]')).toBeNull();
  });
  it("non compare per un'azione non salvabile", async () => {
    await mount(action({ status: "failed" }));
    expect(host.textContent).toBe("");
  });
});
