// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });

let status: Record<string, unknown>; let calls: { url: string; body?: string }[]; let host: HTMLElement; let root: Root;
const okStatus = (cloud = false) => ({ enabled: true, stt: { provider: "p", available: true, configured: true, cloud }, tts: { provider: "p", available: true, configured: true, cloud }, limits: { max_audio_bytes: 1e6, max_tts_chars: 4000, tts_formats: ["mp3"] } });

async function load() {
  vi.resetModules();
  const [{ ComposerVoice, SpeakButton }, ] = await Promise.all([import("./VoiceControls")]);
  return { ComposerVoice, SpeakButton };
}
beforeEach(() => {
  calls = []; status = okStatus(); localStorage.clear();
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), body: init?.body as string | undefined });
    if (String(url).endsWith("/audio/status")) return new Response(JSON.stringify(status), { status: 200, headers: { "Content-Type": "application/json" } });
    if (String(url).endsWith("/audio/speech")) return new Response(new Blob(["x"]), { status: 200 });
    return new Response("{}", { status: 200 });
  }));
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
  vi.stubGlobal("Audio", class { onended: (() => void) | null = null; play = async () => {}; pause = () => {}; });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });
const q = (s: string) => host.querySelector<HTMLElement>(s);

describe("voce in chat", () => {
  it("con l'audio spento non compare nulla", async () => {
    status = { ...okStatus(), enabled: false };
    const { ComposerVoice } = await load();
    await act(async () => root.render(<ComposerVoice value="" setValue={() => {}} />)); await flush();
    expect(q('[data-testid="mic-button"]')).toBeNull();
    expect(q('[data-testid="autoread-toggle"]')).toBeNull();
  });
  it("con l'audio attivo compaiono microfono e lettura automatica, che si ricorda", async () => {
    const { ComposerVoice } = await load();
    await act(async () => root.render(<ComposerVoice value="" setValue={() => {}} />)); await flush();
    expect(q('[data-testid="mic-button"]')).not.toBeNull();
    await act(async () => { q('[data-testid="autoread-toggle"]')!.click(); });
    expect(localStorage.getItem("jarvis.voice.autoread")).toBe("1");
  });
  it("«Ascolta» manda a /audio/speech solo il testo pulito, senza codice", async () => {
    const { SpeakButton } = await load();
    await act(async () => root.render(<SpeakButton id="m1" text={"Ciao **mondo**\n```py\nsecret()\n```"} className="x" />)); await flush();
    await act(async () => { q('[data-testid="speak-button"]')!.click(); }); await flush();
    const sp = calls.find((c) => c.url.endsWith("/audio/speech"))!;
    expect(JSON.parse(sp.body!)).toMatchObject({ text: "Ciao mondo", format: "mp3" });
  });
  it("con un provider in cloud chiede il consenso e, se rifiutato, non invia nulla", async () => {
    status = okStatus(true);
    vi.stubGlobal("confirm", vi.fn(() => false));
    const { SpeakButton } = await load();
    await act(async () => root.render(<SpeakButton id="m2" text="Ciao" className="x" />)); await flush();
    await act(async () => { q('[data-testid="speak-button"]')!.click(); }); await flush();
    expect(calls.some((c) => c.url.endsWith("/audio/speech"))).toBe(false);
    expect(localStorage.getItem("jarvis.voice.consent")).toBeNull();
  });
});
