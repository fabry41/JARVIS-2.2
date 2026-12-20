import React from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react-dom/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

type Call = { method: string; url: string; body?: string };
let calls: Call[];
let routes: Record<string, () => { status: number; body: unknown }>;

const DIAG = {
  status: "ok",
  database: { status: "ok" },
  services: {
    qdrant: { status: "ok" },
    searxng: { status: "degraded" },
    omniroute: { status: "unreachable" },
  },
  hardware: { ram_total_mb: 16000, ram_used_mb: 8000, ram_percent: 50, cpu_percent: 95 },
};

function mockFetch() {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url).replace("http://localhost:8000", "");
    calls.push({ method: init?.method ?? "GET", url: u, body: init?.body as string | undefined });
    const handler = routes[u];
    const { status, body } = handler ? handler() : { status: 200, body: [] };
    return { ok: status < 400, status, statusText: "x", json: async () => body } as any;
  }));
  vi.stubGlobal("WebSocket", class { onopen: any; onmessage: any; onclose: any; close() {} });
}

const tick = (ms = 50) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });

let root: Root | null = null;
let host: HTMLDivElement | null = null;
async function mount(el: React.ReactElement) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}
beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
  routes = {};
  mockFetch();
  window.scrollTo = vi.fn() as any;                 // jsdom non lo implementa; framer-motion lo chiama per misurare i layout
});
afterEach(async () => {
  if (root) { await act(async () => root!.unmount()); root = null; }
  host?.remove();
  vi.unstubAllGlobals();
});

async function freshStore(persisted?: Record<string, unknown>) {
  if (persisted) localStorage.setItem("jarvis-store", JSON.stringify({ state: persisted, version: 0 }));
  return (await import("@/store")).useJarvisStore;
}

const buttonByText = (re: RegExp) =>
  Array.from(host!.querySelectorAll("button")).find((b) => re.test(b.textContent ?? "")) as HTMLButtonElement;

async function type(label: string, value: string) {
  const input = host!.querySelector(`input[id="${label.toLowerCase().replace(/\s+/g, "-")}"]`) as HTMLInputElement;
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  await act(async () => {
    setter.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

describe("login", () => {
  it("senza credenziali mostra l'errore e non chiama il backend", async () => {
    await freshStore();
    const { default: LoginPage } = await import("@/components/LoginPage");
    await mount(<LoginPage />);
    expect(host!.textContent).toContain("Accedi per continuare");
    await act(async () => { buttonByText(/^Accedi$/).click(); });
    await tick(300);
    expect(host!.querySelector('[role="alert"]')!.textContent).toContain("Inserisci username e password.");
    expect(calls.length).toBe(0);
  });

  it("con credenziali valide fa il login e salva il token", async () => {
    routes["/auth/login"] = () => ({ status: 200, body: { access_token: "tok-123", token_type: "bearer" } });
    const store = await freshStore();
    const { default: LoginPage } = await import("@/components/LoginPage");
    await mount(<LoginPage />);
    await type("Username", "giovanni");
    await type("Password", "segreta");
    await act(async () => { buttonByText(/^Accedi$/).click(); });
    await tick(100);
    expect(JSON.parse(calls.find((c) => c.url === "/auth/login")!.body!)).toEqual({ username: "giovanni", password: "segreta" });
    expect(store.getState().token).toBe("tok-123");
    expect(store.getState().username).toBe("giovanni");
  });

  it("con credenziali sbagliate mostra l'errore di accesso", async () => {
    routes["/auth/login"] = () => ({ status: 401, body: { detail: "no" } });
    await freshStore();
    const { default: LoginPage } = await import("@/components/LoginPage");
    await mount(<LoginPage />);
    await type("Username", "x");
    await type("Password", "y");
    await act(async () => { buttonByText(/^Accedi$/).click(); });
    await tick(300);
    expect(host!.querySelector('[role="alert"]')!.textContent).toContain("Credenziali non valide");
  });
});

describe("onboarding", () => {
  it("percorso completo: benvenuto → accesso → verifica sistema → fine", async () => {
    routes["/auth/login"] = () => ({ status: 200, body: { access_token: "tok", token_type: "bearer" } });
    routes["/diagnostics"] = () => ({ status: 200, body: DIAG });
    const store = await freshStore();
    const { default: Onboarding } = await import("@/components/onboarding/OnboardingWizard");
    const onComplete = vi.fn();
    await mount(<Onboarding onComplete={onComplete} />);

    expect(host!.textContent).toContain("Benvenuto in JARVIS 2.2");
    expect(host!.querySelector('li[aria-current="step"]')!.textContent).toBe("1");
    await act(async () => { buttonByText(/Inizia/).click(); });
    await tick(500);

    expect(host!.textContent).toContain("Configura accesso");
    expect(host!.textContent).not.toContain("Benvenuto in JARVIS 2.2");     // il passo precedente è uscito
    expect(host!.querySelector('li[aria-current="step"]')!.textContent).toBe("2");
    await type("Username", "giovanni");
    await type("Password", "segreta");
    await act(async () => { buttonByText(/Continua/).click(); });
    await tick(600);

    expect(host!.textContent).toContain("Verifica sistema");
    expect(store.getState().token).toBe("tok");
    const text = host!.textContent!;
    expect(text).toContain("Attivo");
    expect(text).toContain("Degradato");
    expect(text).toContain("Non raggiungibile");
    expect(host!.querySelectorAll('[role="meter"]').length).toBe(2);

    await act(async () => { buttonByText(/Inizia a usare JARVIS/).click(); });
    expect(onComplete).toHaveBeenCalledTimes(1);
    expect(store.getState().settings.onboardingCompleted).toBe(true);
  });

  it("senza credenziali resta al passo 2 con l'errore", async () => {
    await freshStore();
    const { default: Onboarding } = await import("@/components/onboarding/OnboardingWizard");
    await mount(<Onboarding onComplete={() => {}} />);
    await act(async () => { buttonByText(/Inizia/).click(); });
    await tick(500);
    await act(async () => { buttonByText(/Continua/).click(); });
    await tick(300);
    expect(host!.querySelector('[role="alert"]')!.textContent).toContain("Inserisci username e password.");
    expect(calls.length).toBe(0);
  });
});

describe("diagnostica e impostazioni", () => {
  it("le tre schede si aprono una alla volta e segnalano quella attiva", async () => {
    routes["/diagnostics"] = () => ({ status: 200, body: DIAG });
    await freshStore({ token: "t", username: "u" });
    const { default: View } = await import("@/components/diagnostics/DiagnosticsView");
    await mount(<View />);
    await tick(300);

    const tab = (name: RegExp) => Array.from(host!.querySelectorAll('[role="tab"]')).find((b) => name.test(b.textContent ?? "")) as HTMLButtonElement;
    expect(tab(/Impostazioni/).getAttribute("aria-selected")).toBe("true");
    expect(host!.querySelectorAll('[role="tabpanel"]').length).toBe(1);
    expect(host!.textContent).toContain("Salva impostazioni");

    await act(async () => { tab(/Diagnostica/).click(); });
    await tick(500);
    expect(tab(/Diagnostica/).getAttribute("aria-selected")).toBe("true");
    expect(tab(/Impostazioni/).getAttribute("aria-selected")).toBe("false");
    expect(host!.textContent).toContain("Stato servizi");
    expect(host!.textContent).toContain("Backend FastAPI");
    expect(host!.textContent).toContain("Degradato");
    expect(host!.querySelector('[role="meter"][aria-label="CPU"]')!.getAttribute("aria-valuenow")).toBe("95");
    expect(host!.textContent).not.toContain("Salva impostazioni");
    expect(calls.filter((c) => c.url === "/diagnostics").length).toBe(1);

    await act(async () => { tab(/Backup/).click(); });
    await tick(500);
    expect(host!.textContent).toContain("Esporta Dati Sistema (.zip)");
    expect(host!.textContent).toContain("Importa Dati");
  });

  it("salvare le impostazioni le scrive nello store e mostra la conferma", async () => {
    const store = await freshStore({ token: "t", username: "u" });
    const { default: View } = await import("@/components/diagnostics/DiagnosticsView");
    await mount(<View />);
    const url = host!.querySelector('input[id="url-omniroute"]') as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => { setter.call(url, "http://localhost:11500"); url.dispatchEvent(new Event("input", { bubbles: true })); });
    await act(async () => { buttonByText(/Salva impostazioni/).click(); });
    await tick(100);
    expect(store.getState().settings.omnirouteUrl).toBe("http://localhost:11500");
    expect(host!.textContent).toContain("Salvato");
  });

  it("se la diagnostica non risponde lo dice", async () => {
    routes["/diagnostics"] = () => ({ status: 500, body: {} });
    await freshStore({ token: "t", username: "u", activeView: "diagnostics" });
    const { default: View } = await import("@/components/diagnostics/DiagnosticsView");
    await mount(<View />);
    await act(async () => { Array.from(host!.querySelectorAll('[role="tab"]')).find((b) => /Diagnostica/.test(b.textContent ?? ""))!.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    await tick(500);
    expect(host!.textContent).toContain("Impossibile recuperare la diagnostica");
  });
});

describe("viste segnaposto e primitive", () => {
  it("ogni vista mostra titolo, descrizione e fase", async () => {
    const m = await import("@/components/PlaceholderViews");
    const cases: [React.ReactElement, string, string][] = [
      [<m.StudyView />, "Studio", "Fase 7 — LightRAG"],
    ];
    for (const [el, title, phase] of cases) {
      await mount(el);
      expect(host!.querySelector("h2")!.textContent).toBe(title);
      expect(host!.textContent).toContain(phase);
      await act(async () => root!.unmount()); root = null; host!.remove();
    }
  });

  it("Meter limita il valore tra 0 e 100 e StatusBadge usa le etichette di sempre", async () => {
    const { Meter, StatusBadge } = await import("@/components/ui/primitives");
    await mount(<div><Meter label="A" value={150} /><Meter label="B" value={-5} /><Meter label="C" value={NaN} /><StatusBadge status="ok" /><StatusBadge status="warn" /><StatusBadge status="error" /></div>);
    const val = (l: string) => host!.querySelector(`[role="meter"][aria-label="${l}"]`)!.getAttribute("aria-valuenow");
    expect([val("A"), val("B"), val("C")]).toEqual(["100", "0", "0"]);
    expect(host!.textContent).toContain("Attivo");
    expect(host!.textContent).toContain("Degradato");
    expect(host!.textContent).toContain("Non raggiungibile");
  });
});
