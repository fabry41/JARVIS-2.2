import { describe, expect, it } from "vitest";
import type { AutomationInfo } from "./api";
import { bodyFromForm, emptyForm, formFromAutomation, whenText } from "./automations";

describe("bodyFromForm", () => {
  it("chiede i dati mancanti", () => {
    expect(bodyFromForm(emptyForm())).toEqual({ error: "Dai un nome all'automazione." });
    expect(bodyFromForm({ ...emptyForm(), name: "A" })).toEqual({ error: "Scrivi che cosa deve fare." });
    expect(bodyFromForm({ ...emptyForm(), name: "A", kind: "saved_tool" })).toEqual({ error: "Scegli lo strumento salvato da eseguire." });
    expect(bodyFromForm({ ...emptyForm(), name: "A", prompt: "x", every: "interval", minutes: 2 })).toEqual({ error: "L'intervallo minimo è di 5 minuti." });
  });
  it("giornaliera: tutti i giorni = nessun elenco, altrimenti ordinati", () => {
    const base = { ...emptyForm(), name: " A ", prompt: " fai " };
    expect(bodyFromForm(base)).toMatchObject({ body: { name: "A", prompt: "fai", schedule: { type: "daily", time: "08:00" }, event: null, tool_name: null } });
    const r = bodyFromForm({ ...base, weekdays: [4, 0] }) as { body: { schedule: { weekdays: number[] } } };
    expect(r.body.schedule.weekdays).toEqual([0, 4]);
    const all = bodyFromForm({ ...base, weekdays: [0, 1, 2, 3, 4, 5, 6] }) as { body: { schedule: Record<string, unknown> } };
    expect(all.body.schedule.weekdays).toBeUndefined();
  });
  it("a evento: niente orario; strumento: niente testo", () => {
    const r = bodyFromForm({ ...emptyForm(), name: "A", kind: "saved_tool", toolName: "stato_docker", trigger: "event" }) as unknown as { body: Record<string, unknown> };
    expect(r.body).toMatchObject({ schedule: null, event: "document_uploaded", tool_name: "stato_docker", prompt: null });
  });
});

describe("formFromAutomation / whenText", () => {
  const a = { name: "N", kind: "prompt", prompt: "p", tool_name: null, trigger: "schedule", schedule: { type: "interval", minutes: 30 }, notify: "always" } as AutomationInfo;
  it("riporta l'automazione nel modulo", () => {
    expect(formFromAutomation(a)).toMatchObject({ every: "interval", minutes: 30, notify: "always", prompt: "p" });
  });
  it("dice oggi, domani o la data", () => {
    const now = new Date(2026, 11, 14, 10, 0);
    expect(whenText(new Date(2026, 11, 14, 18, 0).toISOString(), now)).toMatch(/^oggi /);
    expect(whenText(new Date(2026, 11, 15, 8, 0).toISOString(), now)).toMatch(/^domani /);
    expect(whenText(new Date(2026, 11, 20, 8, 0).toISOString(), now)).toMatch(/^20\/12 /);
    expect(whenText(null)).toBe("—");
  });
});
