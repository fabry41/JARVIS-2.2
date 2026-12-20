import { describe, expect, it } from "vitest";
import { fold, highlightParts, isSearchActive, searchTerms } from "./chatSearch";

describe("chatSearch", () => {
  it("fold ignora maiuscole e accenti e conserva la lunghezza", () => {
    expect(fold("Perché è già così")).toBe("perche e gia cosi");
    expect(fold("ÀÈ").length).toBe(2);
  });
  it("termini: duplicati, minimo e massimo", () => {
    expect(searchTerms("  Docker  docker Compose ")).toEqual(["docker", "compose"]);
    expect(searchTerms("a")).toEqual([]);
    expect(searchTerms("   ")).toEqual([]);
    expect(isSearchActive("ab")).toBe(true);
    expect(searchTerms(Array.from({ length: 20 }, (_, i) => `p${i}x`).join(" "))).toHaveLength(8);
  });
  it("evidenzia senza badare ad accenti e maiuscole, e ricompone il testo identico", () => {
    const text = "Perché il Kill Switch è già attivo";
    const parts = highlightParts(text, "perche kill");
    expect(parts.map((p) => p.text).join("")).toBe(text);
    expect(parts.filter((p) => p.match).map((p) => p.text)).toEqual(["Perché", "Kill"]);
  });
  it("nessuna ricerca valida: testo intero non evidenziato", () => {
    expect(highlightParts("abc", "a")).toEqual([{ text: "abc", match: false }]);
    expect(highlightParts("", "abc")).toEqual([{ text: "", match: false }]);
  });
});
