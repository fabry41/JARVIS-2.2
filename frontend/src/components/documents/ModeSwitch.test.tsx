// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import ModeSwitch from "./ModeSwitch";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("ModeSwitch", () => {
  it("mostra il modo attivo con il suo suggerimento e cambia solo cliccando l'altro", async () => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    const onChange = vi.fn();
    await act(async () => root.render(<ModeSwitch mode="map" onChange={onChange} />));
    const tabs = Array.from(host.querySelectorAll("[role=tab]")) as HTMLElement[];
    expect(tabs.map((t) => t.getAttribute("aria-selected"))).toEqual(["true", "false"]);
    expect(host.textContent).toContain("libri");
    await act(async () => tabs[0].click());
    expect(onChange).not.toHaveBeenCalled();
    await act(async () => tabs[1].click());
    expect(onChange).toHaveBeenCalledWith("digest");
    await act(async () => root.render(<ModeSwitch mode="digest" onChange={onChange} />));
    expect(host.textContent).toContain("handoff");
    await act(async () => root.unmount());
    host.remove();
  });
});
