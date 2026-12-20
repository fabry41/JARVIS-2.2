// @vitest-environment jsdom
import React from "react";
import { createRoot } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { afterEach, describe, expect, it } from "vitest";
import { Modal, modalFooterClass } from "@/components/ui/primitives";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement | null = null;
afterEach(() => {
  host?.remove();
  host = null;
});

async function mount(node: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(node);
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 50));
  });
}

describe("Modal su schermi piccoli", () => {
  it("il riquadro ha un'altezza massima legata allo schermo visibile (dvh) e non esce dallo schermo", async () => {
    await mount(<Modal open onClose={() => {}} title="Titolo">contenuto</Modal>);
    const panel = document.querySelector('[data-testid="modal-panel"]') as HTMLElement;
    expect(panel).not.toBeNull();
    expect(panel.style.maxHeight).toContain("100dvh");
    expect(panel.className).toContain("overflow-hidden");
    expect(panel.className).toContain("flex-col");
  });

  it("il corpo scorre da solo (overflow-y-auto, overscroll-contain, pan-y) e contiene i figli", async () => {
    await mount(<Modal open onClose={() => {}} title="Titolo"><p data-testid="figlio">lungo</p></Modal>);
    const body = document.querySelector('[data-testid="modal-body"]') as HTMLElement;
    expect(body.className).toContain("overflow-y-auto");
    expect(body.className).toContain("overscroll-contain");
    expect(body.className).toContain("min-h-0");
    expect(body.style.touchAction).toBe("pan-y");
    expect(body.querySelector('[data-testid="figlio"]')).not.toBeNull();
  });

  it("il titolo sta fuori dal corpo scorrevole (resta visibile)", async () => {
    await mount(<Modal open onClose={() => {}} title="Titolo fisso">x</Modal>);
    const h2 = document.querySelector("h2") as HTMLElement;
    const body = document.querySelector('[data-testid="modal-body"]') as HTMLElement;
    expect(h2.textContent).toBe("Titolo fisso");
    expect(body.contains(h2)).toBe(false);
  });

  it("rispetta le zone sicure dell'iPhone", async () => {
    await mount(<Modal open onClose={() => {}} title="T">x</Modal>);
    const wrapper = (document.querySelector('[data-testid="modal-panel"]') as HTMLElement).parentElement as HTMLElement;
    expect(wrapper.style.paddingTop).toContain("safe-area-inset-top");
    expect(wrapper.style.paddingBottom).toContain("safe-area-inset-bottom");
  });

  it("i pulsanti con modalFooterClass restano incollati in fondo (sticky bottom-0)", async () => {
    await mount(
      <Modal open onClose={() => {}} title="T">
        <div className={`${modalFooterClass} flex`} data-testid="f">ok</div>
      </Modal>,
    );
    const f = document.querySelector('[data-testid="f"]') as HTMLElement;
    expect(f.className).toContain("sticky");
    expect(f.className).toContain("bottom-0");
  });
});
