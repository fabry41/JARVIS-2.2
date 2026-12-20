"use client";

import React, { useState, useCallback } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Key, CheckCircle2, XCircle, Loader2, ArrowRight, Check } from "lucide-react";
import { Button, Input, Card, SectionLabel, StatusBadge, Meter } from "@/components/ui/primitives";
import { AuthLayout } from "@/components/ui/AuthLayout";
import { ThinkingOrb } from "@/components/chat/ThinkingOrb";
import { useJarvisStore } from "@/store";
import { apiDiagnostics, apiLogin } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { DiagnosticsResponse } from "@/types";

type Step = 0 | 1 | 2;

interface OnboardingProps {
  onComplete: () => void;
}

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

// Ogni passo entra da destra e esce a sinistra: si capisce la direzione del percorso.
const STEP_MOTION = {
  initial: { opacity: 0, x: 18 },
  animate: { opacity: 1, x: 0 },
  exit: { opacity: 0, x: -18 },
  transition: { duration: 0.22, ease: EASE_OUT },
};

/** Indicatore dei 3 passi: i completati mostrano la spunta, il corrente ha l'alone, la linea si riempie. */
function Stepper({ step }: { step: Step }) {
  return (
    <ol className="mb-10 flex items-center gap-2" aria-label="Avanzamento configurazione">
      {([0, 1, 2] as Step[]).map((i) => (
        <React.Fragment key={i}>
          <li
            aria-current={step === i ? "step" : undefined}
            className={cn(
              "flex h-7 w-7 items-center justify-center rounded-full border text-xs font-semibold",
              "transition-[background-color,border-color,color,box-shadow] duration-200 ease-out-strong",
              step > i && "border-accent bg-accent text-white",
              step === i && "border-accent/60 bg-accent-muted text-accent-hover shadow-glow",
              step < i && "border-border bg-surface-overlay text-text-muted"
            )}
          >
            {step > i ? <Check className="h-3.5 w-3.5" /> : i + 1}
          </li>
          {i < 2 && (
            <div aria-hidden className="relative h-px w-12 overflow-hidden rounded bg-white/10">
              <motion.div
                className="absolute inset-y-0 left-0 bg-accent"
                initial={false}
                animate={{ width: step > i ? "100%" : "0%" }}
                transition={{ duration: 0.4, ease: EASE_OUT }}
              />
            </div>
          )}
        </React.Fragment>
      ))}
    </ol>
  );
}

function StepHeader({
  icon: Icon,
  title,
  subtitle,
}: {
  icon: React.ElementType;
  title: string;
  subtitle: string;
}) {
  return (
    <div className="flex items-center gap-3">
      <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-accent/20 bg-accent-muted">
        <Icon className="h-5 w-5 text-accent-hover" />
      </div>
      <div>
        <h2 className="text-base font-semibold tracking-tight text-text-primary">{title}</h2>
        <p className="text-xs text-text-secondary">{subtitle}</p>
      </div>
    </div>
  );
}

export default function OnboardingWizard({ onComplete }: OnboardingProps) {
  const [step, setStep] = useState<Step>(0);
  const updateSettings = useJarvisStore((s) => s.updateSettings);
  const setAuth = useJarvisStore((s) => s.setAuth);

  // Step 1 fields
  const [omnirouteUrl, setOmnirouteUrl] = useState("http://host.docker.internal:20128/v1");
  const [omnirouteKey, setOmnirouteKey] = useState(""); // la chiave si inserisce qui (o in .env): mai nel codice
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loginError, setLoginError] = useState("");
  const [loginLoading, setLoginLoading] = useState(false);

  // Step 2
  const [diagnostics, setDiagnostics] = useState<DiagnosticsResponse | null>(null);
  const [diagLoading, setDiagLoading] = useState(false);

  const handleStep1Submit = useCallback(async () => {
    if (!username || !password) {
      setLoginError("Inserisci username e password.");
      return;
    }
    setLoginError("");
    setLoginLoading(true);
    try {
      const resp = await apiLogin(username, password);
      setAuth(resp.access_token, username);
      updateSettings({ omnirouteUrl, omnirouteApiKey: omnirouteKey });
      setStep(2);
      // Avvia subito il system check
      setDiagLoading(true);
      const diag = await apiDiagnostics();
      setDiagnostics(diag);
    } catch {
      setLoginError("Credenziali non valide o backend non raggiungibile.");
    } finally {
      setLoginLoading(false);
      setDiagLoading(false);
    }
  }, [username, password, omnirouteUrl, omnirouteKey, setAuth, updateSettings]);

  const handleComplete = useCallback(() => {
    updateSettings({ onboardingCompleted: true });
    onComplete();
  }, [updateSettings, onComplete]);

  const serviceStatusLevel = (
    s: DiagnosticsResponse["services"][keyof DiagnosticsResponse["services"]]
  ) => {
    if (s.status === "ok") return "ok" as const;
    if (s.status === "degraded") return "warn" as const;
    return "error" as const;
  };

  return (
    <AuthLayout>
      <Stepper step={step} />

      <AnimatePresence mode="wait" initial={false}>
        {/* Step 0 — Benvenuto */}
        {step === 0 && (
          <motion.div key="step-0" {...STEP_MOTION} className="flex max-w-sm flex-col items-center gap-6 text-center">
            <ThinkingOrb size="lg" />
            <div>
              <h1 className="text-2xl font-semibold tracking-tight text-text-primary">Benvenuto in JARVIS 2.2</h1>
              <p className="mt-2 text-sm leading-relaxed text-text-secondary">
                Il tuo assistente IA personale, locale e privato.
                Configuriamolo insieme in pochi passaggi.
              </p>
            </div>
            <Button size="lg" className="mt-2 w-full" onClick={() => setStep(1)}>
              Inizia <ArrowRight className="h-4 w-4" />
            </Button>
          </motion.div>
        )}

        {/* Step 1 — Credenziali + OmniRoute */}
        {step === 1 && (
          <motion.div key="step-1" {...STEP_MOTION} className="flex w-full max-w-sm flex-col gap-5">
            <StepHeader icon={Key} title="Configura accesso" subtitle="Le credenziali create durante il setup" />

            <Card className="flex flex-col gap-3 p-4">
              <Input
                label="Username"
                placeholder="admin"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
              <Input
                label="Password"
                type="password"
                placeholder="••••••••"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && handleStep1Submit()}
              />
            </Card>

            <Card className="flex flex-col gap-3 p-4">
              <SectionLabel>OmniRoute (opzionale ora)</SectionLabel>
              <Input
                label="URL OmniRoute"
                placeholder="http://localhost:11500"
                value={omnirouteUrl}
                onChange={(e) => setOmnirouteUrl(e.target.value)}
              />
              <Input
                label="API Key OmniRoute"
                type="password"
                placeholder="sk-..."
                value={omnirouteKey}
                onChange={(e) => setOmnirouteKey(e.target.value)}
              />
            </Card>

            <AnimatePresence initial={false}>
              {loginError && (
                <motion.div
                  key="error"
                  role="alert"
                  className="overflow-hidden"
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  exit={{ opacity: 0, height: 0 }}
                  transition={{ duration: 0.2, ease: EASE_OUT }}
                >
                  <p className="flex items-center gap-1.5 rounded-lg border border-status-error/20 bg-status-error/10 px-3 py-2 text-xs text-status-error">
                    <XCircle className="h-3.5 w-3.5 flex-shrink-0" /> {loginError}
                  </p>
                </motion.div>
              )}
            </AnimatePresence>

            <Button size="lg" className="w-full" onClick={handleStep1Submit} disabled={loginLoading}>
              {loginLoading ? (
                <Loader2 className="h-4 w-4 animate-spin" aria-label="Verifica in corso" />
              ) : (
                <>
                  Continua <ArrowRight className="h-4 w-4" />
                </>
              )}
            </Button>
          </motion.div>
        )}

        {/* Step 2 — System Check */}
        {step === 2 && (
          <motion.div key="step-2" {...STEP_MOTION} className="flex w-full max-w-sm flex-col gap-5">
            <StepHeader icon={CheckCircle2} title="Verifica sistema" subtitle="Controllo di tutti i servizi" />

            <Card className="flex flex-col gap-3 p-4">
              {diagLoading && (
                <div className="flex items-center gap-2 text-sm text-text-secondary">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  Controllo in corso…
                </div>
              )}
              {diagnostics && (
                <>
                  {(
                    [
                      ["Backend", "ok"],
                      ["Database", diagnostics.database.status === "ok" ? "ok" : "error"],
                      ["Qdrant", serviceStatusLevel(diagnostics.services.qdrant)],
                      ["SearxNG", serviceStatusLevel(diagnostics.services.searxng)],
                      ["OmniRoute", serviceStatusLevel(diagnostics.services.omniroute)],
                    ] as [string, "ok" | "warn" | "error" | "unknown"][]
                  ).map(([name, level], i) => (
                    <motion.div
                      key={name}
                      className="flex items-center justify-between"
                      initial={{ opacity: 0, y: 6 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{ duration: 0.25, ease: EASE_OUT, delay: i * 0.05 }}
                    >
                      <span className="text-sm text-text-secondary">{name}</span>
                      <StatusBadge status={level} />
                    </motion.div>
                  ))}
                  <div className="mt-1 grid grid-cols-2 gap-4 border-t border-white/5 pt-4">
                    <Meter label="RAM" value={diagnostics.hardware.ram_percent} />
                    <Meter label="CPU" value={diagnostics.hardware.cpu_percent} />
                  </div>
                </>
              )}
            </Card>

            <Button size="lg" className="w-full" onClick={handleComplete} disabled={diagLoading}>
              Inizia a usare JARVIS
            </Button>
          </motion.div>
        )}
      </AnimatePresence>
    </AuthLayout>
  );
}
