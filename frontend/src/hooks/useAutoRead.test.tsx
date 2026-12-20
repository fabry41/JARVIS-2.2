// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const spoken: string[] = [];
vi.mock("@/hooks/useVoice", () => ({ speak: vi.fn(async (_k: string, t: string) => { spoken.push(t); return null; }) }));
import { useAutoRead } from "./useAutoRead";
import type { ChatMessage } from "@/types";

const msg = (id: string, role: "user" | "assistant", content: string): ChatMessage => ({ id, role, content, created_at: "" });
function Probe({ s, m }: { s: boolean; m: ChatMessage[] }) { useAutoRead(s, m); return null; }
const root = () => createRoot(document.createElement("div"));
const render = (r: ReturnType<typeof root>, s: boolean, m: ChatMessage[]) => act(async () => { r.render(<Probe s={s} m={m} />); });

beforeEach(() => { spoken.length = 0; localStorage.clear(); });

describe("useAutoRead", () => {
  it("legge la risposta nuova quando lo streaming finisce, anche se arriva dopo", async () => {
    localStorage.setItem("jarvis.voice.autoread", "1");
    const r = root(); const base = [msg("u0", "user", "ciao"), msg("a0", "assistant", "vecchia")];
    await render(r, false, base);
    await render(r, true, base);
    await render(r, false, base); // finito ma il messaggio nuovo non c'è ancora: non si rilegge la vecchia
    expect(spoken).toEqual([]);
    await render(r, false, [...base, msg("u1", "user", "domanda"), msg("a1", "assistant", "<think>x</think>Risposta nuova")]);
    expect(spoken).toEqual(["Risposta nuova"]);
  });
  it("con l'opzione spenta non legge, e caricare una cronologia non legge nulla", async () => {
    const r = root(); const base = [msg("a0", "assistant", "vecchia")];
    await render(r, false, []);
    await render(r, false, base);
    expect(spoken).toEqual([]);
    await render(r, true, base); await render(r, false, [...base, msg("a1", "assistant", "nuova")]);
    expect(spoken).toEqual([]);
  });
});
