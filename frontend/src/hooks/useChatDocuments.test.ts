// @vitest-environment jsdom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const calls: string[][] = [];
let failFirstWith: string | null = null;
vi.mock("@/lib/api", async (orig) => {
  const real = await orig<typeof import("@/lib/api")>();
  return {
    ...real,
    apiSetChatDocuments: vi.fn(async (_chat: string, ids: string[]) => {
      calls.push(ids);
      if (failFirstWith && calls.length === 1) throw new real.ApiError(422, failFirstWith);
      return { doc_ids: ids };
    }),
  };
});

import { unknownDocIds, useChatDocuments } from "./useChatDocuments";
import { useJarvisStore } from "@/store";

/** Gli hook girano solo dentro un componente: se ne monta uno minimo e si restituisce `setSelection`. */
function mountHook(): ReturnType<typeof useChatDocuments> {
  let api!: ReturnType<typeof useChatDocuments>;
  const C = () => { api = useChatDocuments(); return null; };
  act(() => { createRoot(document.createElement("div")).render(React.createElement(C)); });
  return api;
}

beforeEach(() => { calls.length = 0; failFirstWith = null; useJarvisStore.setState({ activeChatId: "c1", selectedDocIds: [], docsNotice: null } as never); });

describe("unknownDocIds", () => {
  it("legge gli id dal messaggio del server", () => {
    expect(unknownDocIds("Documenti non trovati: a-1, b-2.")).toEqual(["a-1", "b-2"]);
    expect(unknownDocIds("altro errore")).toEqual([]);
  });
});

describe("scelta documenti con un id che non esiste più", () => {
  it("toglie l'id sparito e riprova, senza mostrare errore", async () => {
    failFirstWith = "Documenti non trovati: vecchio.";
    const { setSelection } = mountHook();
    await setSelection(["vecchio", "nuovo"]);
    expect(calls).toEqual([["vecchio", "nuovo"], ["nuovo"]]);
    expect(useJarvisStore.getState().selectedDocIds).toEqual(["nuovo"]);
    expect(useJarvisStore.getState().docsNotice).toBeNull();
  });
  it("un altro errore continua a mostrarsi e ripristina la scelta", async () => {
    failFirstWith = "Errore qualsiasi";
    useJarvisStore.setState({ selectedDocIds: ["x"] } as never);
    await mountHook().setSelection(["x", "y"]);
    expect(calls).toHaveLength(1);
    expect(useJarvisStore.getState().selectedDocIds).toEqual(["x"]);
    expect(useJarvisStore.getState().docsNotice).toMatchObject({ kind: "error" });
  });
});
