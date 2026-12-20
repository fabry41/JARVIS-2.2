import { describe, expect, it } from "vitest";
import { KILL_SWITCHES, activeCategories, killSwitchInfo, validateRootInput } from "./tools";
import { errorMessage } from "./agui";
import type { ToolsPolicy } from "../types";

const policy = (switches: Record<string, boolean>): ToolsPolicy =>
  ({ kill_switches: switches, allowlist: [], limits: {} }) as unknown as ToolsPolicy;

describe("Kill Switch «Conoscenza» (Blocco 7.3)", () => {
  it("è presente, per ultima, con descrizione e avviso di sblocco che parlano di taint e approvazione", () => {
    expect(KILL_SWITCHES.map((k) => k.name)).toEqual(["host_terminal", "terminal", "filesystem", "external", "knowledge"]);
    const info = killSwitchInfo("knowledge");
    expect(info.label).toBe("Conoscenza");
    expect(info.description).toMatch(/sola lettura/);
    expect(info.unlockWarning).toMatch(/approvazione/);
  });

  it("è attiva solo se il backend dice esplicitamente false (dato mancante = bloccata)", () => {
    expect(activeCategories(policy({ terminal: true, filesystem: true, external: true, knowledge: false }))).toEqual(["knowledge"]);
    expect(activeCategories(policy({ terminal: true, filesystem: true, external: true }))).toEqual([]);
    expect(activeCategories(policy({ terminal: false, filesystem: false, external: false, knowledge: false }))).toEqual([
      "terminal",
      "filesystem",
      "external",
      "knowledge",
    ]);
    expect(activeCategories(null)).toEqual([]);
  });

  it("ogni Kill Switch ha etichetta, descrizione e avviso non vuoti", () => {
    for (const ks of KILL_SWITCHES) {
      expect(ks.label.length).toBeGreaterThan(0);
      expect(ks.description.length).toBeGreaterThan(10);
      expect(ks.unlockWarning.length).toBeGreaterThan(10);
    }
  });

  it("un nome sconosciuto solleva errore", () => {
    expect(() => killSwitchInfo("nope" as never)).toThrow(/sconosciuto/);
  });

  it("i codici d'errore della ricerca hanno un messaggio leggibile", () => {
    expect(errorMessage("knowledge_blocked", "")).toMatch(/Conoscenza|conoscenza/);
    expect(errorMessage("knowledge_disabled", "")).toMatch(/disattivato/);
  });
});

describe("validateRootInput con percorsi Windows", () => {
  it("accetta un percorso Windows (lo converte il backend) e rifiuta «..» e i relativi", () => {
    expect(validateRootInput("C:\\Users\\te\\Progetti")).toBeNull();
    expect(validateRootInput("c:/Users/te")).toBeNull();
    expect(validateRootInput("C:\\Users\\..\\x")).toMatch(/\.\./);
    expect(validateRootInput("progetti/app")).toMatch(/assoluto/);
    expect(validateRootInput("/workspace/app")).toBeNull();
  });
});
