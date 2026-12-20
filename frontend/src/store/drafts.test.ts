import { beforeEach, describe, expect, it } from "vitest";
import { NEW_CHAT_DRAFT_KEY, draftKey, useDraftStore } from "./drafts";

describe("drafts", () => {
  beforeEach(() => useDraftStore.setState({ drafts: {} }));
  it("separa le bozze per chat", () => {
    useDraftStore.getState().setDraft("a", "uno");
    useDraftStore.getState().setDraft(NEW_CHAT_DRAFT_KEY, "nuova");
    expect(useDraftStore.getState().drafts).toEqual({ a: "uno", [NEW_CHAT_DRAFT_KEY]: "nuova" });
  });
  it("svuotare elimina la bozza e quella della nuova chat", () => {
    const s = useDraftStore.getState();
    s.setDraft("a", "uno");
    s.setDraft(NEW_CHAT_DRAFT_KEY, "nuova");
    s.setDraft("a", "");
    expect(useDraftStore.getState().drafts).toEqual({});
  });
  it("chat assente = nuova chat", () => {
    expect(draftKey(null)).toBe(NEW_CHAT_DRAFT_KEY);
    expect(draftKey("x")).toBe("x");
  });
});
