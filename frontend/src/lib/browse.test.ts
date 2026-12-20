import { describe, expect, it } from "vitest";
import { crumbs, formatSize } from "./browse";

describe("browse", () => {
  it("formatSize", () => {
    expect(formatSize(500)).toBe("500 B");
    expect(formatSize(2048)).toBe("2 KB");
    expect(formatSize(1572864)).toBe("1,5 MB");
  });
  it("crumbs dalla radice alla cartella", () => {
    expect(crumbs("/w/p/src/app", "/w/p")).toEqual([
      { label: "p", path: "/w/p" }, { label: "src", path: "/w/p/src" }, { label: "app", path: "/w/p/src/app" },
    ]);
    expect(crumbs("", "/w/p")).toEqual([]);
  });
});
