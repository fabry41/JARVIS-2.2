import { describe, expect, it } from "vitest";
import { SOURCE_HREF_PREFIX, linkifyCitations } from "./sources";

const src = (n: number) => ({ n, doc_id: "d", filename: "f.pdf", pagina: n }) as never;

describe("linkifyCitations: badge consecutivi", () => {
  it("separa [2][3][5] con uno spazio sottile, così non si leggono come «235»", () => {
    const out = linkifyCitations("Vero [2][3][5].", [src(2), src(3), src(5)]);
    expect(out).toBe(`Vero [2](${SOURCE_HREF_PREFIX}2) [3](${SOURCE_HREF_PREFIX}3) [5](${SOURCE_HREF_PREFIX}5).`);
  });
  it("anche per [2, 3]", () => {
    expect(linkifyCitations("x [2, 3]", [src(2), src(3)])).toContain(" ");
  });
  it("lascia stare numeri sconosciuti e il codice", () => {
    expect(linkifyCitations("a [9]", [src(2)])).toBe("a [9]");
    expect(linkifyCitations("`[2][3]`", [src(2), src(3)])).toBe("`[2][3]`");
  });
});
