"use client";

import React, { useEffect, useState } from "react";
import { useJarvisStore } from "@/store";
import { apiRefreshToken } from "@/lib/api";
import { startupState } from "@/lib/startup";
import { setTokenProvider } from "@/lib/api";
import OnboardingWizard from "@/components/onboarding/OnboardingWizard";
import LoginPage from "@/components/LoginPage";
import AppShell from "@/components/AppShell";
import { ThinkingOrb } from "@/components/chat/ThinkingOrb";

type AppState = "loading" | "onboarding" | "login" | "app";

export default function HomePage() {
  const [appState, setAppState] = useState<AppState>("loading");
  const { setAuth, clearAuth } = useJarvisStore();

  useEffect(() => {
    let cancelled = false;

    async function init() {
      // Si legge lo stato PERSISTITO adesso: i valori catturati al primo render sono quelli di default, perché
      // durante l'idratazione di React zustand restituisce lo stato iniziale (prima del localStorage) e
      // questo effetto, che gira una volta sola, vedrebbe «onboarding non fatto, nessun token» anche a refresh normale.
      const { settings, token } = useJarvisStore.getState();
      const start = startupState(settings.onboardingCompleted, token);
      // Primo avvio assoluto (nessun accesso fatto): mostra onboarding
      if (start === "onboarding") {
        if (!cancelled) setAppState("onboarding");
        return;
      }

      // Nessun token salvato: vai al login
      if (start === "login") {
        if (!cancelled) setAppState("login");
        return;
      }
      // Ha un token: l'onboarding è di fatto fatto, si ricorda per i prossimi avvii
      if (!settings.onboardingCompleted) useJarvisStore.getState().updateSettings({ onboardingCompleted: true });

      // Token presente: prova a rinnovarlo automaticamente
      setTokenProvider(() => token);
      try {
        const refreshed = await apiRefreshToken();
        if (!cancelled) {
          // Aggiorna token nello store con quello fresco (scadenza estesa)
          const username = useJarvisStore.getState().username ?? "admin";
          setAuth(refreshed.access_token, username);
          setAppState("app");
        }
      } catch {
        // Token scaduto o non valido: vai al login (non all'onboarding)
        if (!cancelled) {
          clearAuth();
          setAppState("login");
        }
      }
    }

    init();
    return () => { cancelled = true; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Dopo onboarding completato → vai all'app
  const handleOnboardingComplete = () => setAppState("app");

  // Dopo login → vai all'app (lo store è già aggiornato da LoginPage/OnboardingWizard)
  // La re-render avviene automaticamente perché lo store cambia

  // Schermata di caricamento
  if (appState === "loading") {
    return (
      <div className="flex h-full items-center justify-center bg-surface">
        <div role="status" className="flex flex-col items-center gap-4">
          <ThinkingOrb size="md" active />
          <span className="text-xs text-text-muted">Avvio di JARVIS…</span>
        </div>
      </div>
    );
  }

  if (appState === "onboarding") {
    return <OnboardingWizard onComplete={handleOnboardingComplete} />;
  }

  if (appState === "login") {
    // Osserva il token: quando viene settato (dopo login) vai all'app
    return <LoginPageWrapper onSuccess={() => setAppState("app")} />;
  }

  return <AppShell />;
}

// Wrapper che porta all'app dopo il login riuscito
function LoginPageWrapper({ onSuccess }: { onSuccess: () => void }) {
  const token = useJarvisStore((s) => s.token);

  useEffect(() => {
    if (token) onSuccess();
  }, [token, onSuccess]);

  return <LoginPage />;
}
