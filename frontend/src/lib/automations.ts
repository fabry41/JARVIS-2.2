/** Automazioni (Blocco 12.2): dal modulo dell'interfaccia al corpo della richiesta, e viceversa. Parti pure, provabili da sole. */
import type { AutomationInfo, AutomationInput, AutomationSchedule } from "@/lib/api";

export interface AutomationForm {
  name: string; kind: "prompt" | "saved_tool"; prompt: string; toolName: string;
  trigger: "schedule" | "event"; every: "daily" | "interval"; time: string; weekdays: number[]; minutes: number;
  notify: "always" | "problems" | "never";
}

export const WEEKDAYS = ["Lun", "Mar", "Mer", "Gio", "Ven", "Sab", "Dom"];

export const emptyForm = (): AutomationForm => ({
  name: "", kind: "prompt", prompt: "", toolName: "", trigger: "schedule", every: "daily", time: "08:00", weekdays: [], minutes: 60, notify: "problems",
});

export function formFromAutomation(a: AutomationInfo): AutomationForm {
  const s = a.schedule;
  return {
    name: a.name, kind: a.kind, prompt: a.prompt ?? "", toolName: a.tool_name ?? "", trigger: a.trigger,
    every: s?.type === "interval" ? "interval" : "daily", time: s?.type === "daily" ? s.time : "08:00",
    weekdays: s?.type === "daily" ? s.weekdays ?? [] : [], minutes: s?.type === "interval" ? s.minutes : 60, notify: a.notify,
  };
}

/** Corpo della richiesta, oppure il motivo per cui il modulo non è ancora completo (il backend ricontrolla comunque tutto). */
export function bodyFromForm(f: AutomationForm, enabled = true): { body: AutomationInput } | { error: string } {
  const name = f.name.trim();
  if (!name) return { error: "Dai un nome all'automazione." };
  if (f.kind === "prompt" && !f.prompt.trim()) return { error: "Scrivi che cosa deve fare." };
  if (f.kind === "saved_tool" && !f.toolName) return { error: "Scegli lo strumento salvato da eseguire." };
  let schedule: AutomationSchedule | null = null;
  if (f.trigger === "schedule") {
    if (f.every === "interval") {
      if (!Number.isInteger(f.minutes) || f.minutes < 5) return { error: "L'intervallo minimo è di 5 minuti." };
      schedule = { type: "interval", minutes: f.minutes };
    } else {
      if (!/^\d{1,2}:\d{2}$/.test(f.time)) return { error: "Scegli l'ora." };
      schedule = f.weekdays.length && f.weekdays.length < 7 ? { type: "daily", time: f.time, weekdays: [...f.weekdays].sort() } : { type: "daily", time: f.time };
    }
  }
  return {
    body: {
      name, kind: f.kind, prompt: f.kind === "prompt" ? f.prompt.trim() : null, tool_name: f.kind === "saved_tool" ? f.toolName : null, model: "auto",
      trigger: f.trigger, schedule, event: f.trigger === "event" ? "document_uploaded" : null, notify: f.notify, enabled,
    },
  };
}

export const STATUS_LABEL: Record<string, string> = {
  completed: "andata bene", problem: "con un problema", failed: "non riuscita", skipped: "saltata (backend spento)",
};

/** «oggi 08:00», «domani 08:00» o «15/12 08:00» nel fuso del browser. */
export function whenText(iso: string | null, now: Date = new Date()): string {
  if (!iso) return "—";
  const d = new Date(iso);
  const hm = d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit" });
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(d) - day(now)) / 86_400_000);
  if (diff === 0) return `oggi ${hm}`;
  if (diff === 1) return `domani ${hm}`;
  if (diff === -1) return `ieri ${hm}`;
  return `${d.toLocaleDateString("it-IT", { day: "2-digit", month: "2-digit" })} ${hm}`;
}
