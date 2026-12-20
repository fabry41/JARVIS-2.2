import { describe, expect, it } from "vitest";
import { appendTranscript, pickRecorderMime, textForSpeech } from "./voice";

describe("textForSpeech", () => {
  it("toglie codice, link, citazioni, tabelle e simboli", () => {
    const md = "# Titolo\n\nEcco **il punto** [1] con un [link](https://x.it) e `codice`.\n\n```py\nprint(1)\n```\n\n| a | b |\n|---|---|\n\n- primo\n- secondo";
    const t = textForSpeech(md, 4000);
    expect(t).toBe("Titolo Ecco il punto con un link e codice. primo secondo");
    expect(t).not.toMatch(/print|https|\*|\[1\]|\|/);
  });
  it("taglia all'ultima frase intera quando supera il limite", () => {
    const t = textForSpeech("Prima frase completa. Seconda frase completa. Terza frase che non entra tutta", 50);
    expect(t).toBe("Prima frase completa. Seconda frase completa.");
    expect(t.length).toBeLessThanOrEqual(50);
  });
  it("senza frasi taglia su uno spazio, non a metà parola", () => {
    expect(textForSpeech("parola ".repeat(20), 30).endsWith("parola")).toBe(true);
  });
});

describe("pickRecorderMime / appendTranscript", () => {
  it("sceglie il primo formato supportato (Safari: mp4)", () => {
    expect(pickRecorderMime((m) => m === "audio/mp4")).toEqual({ mime: "audio/mp4", ext: "m4a" });
    expect(pickRecorderMime(() => true).ext).toBe("webm");
    expect(pickRecorderMime(() => false).mime).toBe("");
  });
  it("accoda la trascrizione con uno spazio solo se serve", () => {
    expect(appendTranscript("ciao", "come va")).toBe("ciao come va");
    expect(appendTranscript("ciao ", "come va")).toBe("ciao come va");
    expect(appendTranscript("", " ciao ")).toBe("ciao");
    expect(appendTranscript("ciao", "  ")).toBe("ciao");
  });
});
