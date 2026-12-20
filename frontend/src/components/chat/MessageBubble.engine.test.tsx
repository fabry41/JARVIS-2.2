// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import MessageBubble from "./MessageBubble";
import { messageRouteFrom } from "@/lib/route";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLElement; let root: Root;
beforeEach(() => { host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host); });
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

const msg = (route: unknown) => ({ id: "a1", role: "assistant", content: "Risposta", created_at: "", ...(route ? { route } : {}) }) as never;
const badge = () => host.querySelector('[data-testid="engine-badge"]') as HTMLElement | null;

describe("badge del motore nella risposta", () => {
  it("decisione del modello: «Decision 1 · 0,90», non evidenziato come ripiego", async () => {
    const route = messageRouteFrom({ route: "direct", source: "decision", engine: { source: "decision", model_confidence: 0.9, agree: true, heuristic_route: "direct" } });
    await act(async () => { root.render(<MessageBubble message={msg(route)} />); });
    expect(badge()?.textContent).toBe("Decision 1 · 0,90");
    expect(badge()?.getAttribute("data-fallback")).toBe("false");
    expect(host.textContent).toContain("Rotta: Diretta · auto");
  });
  it("ripiego: «Euristica · timeout», evidenziato", async () => {
    const route = messageRouteFrom({ route: "direct", source: "heuristic", engine: { source: "heuristic-fallback", reason: "timeout" } });
    await act(async () => { root.render(<MessageBubble message={msg(route)} />); });
    expect(badge()?.textContent).toBe("Euristica · timeout");
    expect(badge()?.getAttribute("data-fallback")).toBe("true");
    expect(badge()?.title).toContain("Ha deciso l'euristica locale");
  });
  it("senza engine (rotta manuale o messaggi vecchi) nessun badge", async () => {
    await act(async () => { root.render(<MessageBubble message={msg(messageRouteFrom({ route: "web", source: "forced" }))} />); });
    expect(badge()).toBeNull();
    await act(async () => { root.render(<MessageBubble message={msg(messageRouteFrom({ route: "web", source: "heuristic" }))} />); });
    expect(badge()).toBeNull();
  });
});
