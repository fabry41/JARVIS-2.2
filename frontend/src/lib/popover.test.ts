import { describe, expect, it } from "vitest";
import { popoverMaxHeight } from "./popover";

describe("popoverMaxHeight", () => {
  it("usa lo spazio sopra il pulsante", () => expect(popoverMaxHeight(500)).toBe(478));
  it("non supera il tetto", () => expect(popoverMaxHeight(2000)).toBe(704));
  it("non scende sotto il minimo", () => expect(popoverMaxHeight(50)).toBe(160));
  it("tiene conto dell'intestazione che ritaglia il contenuto", () => expect(popoverMaxHeight(643, 704, 54)).toBe(567));
  it("valore non valido: tetto", () => expect(popoverMaxHeight(NaN)).toBe(704));
});
