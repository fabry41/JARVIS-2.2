export type StartupState = "onboarding" | "login" | "refresh";

/**
 * Dove portare l'utente all'avvio (dopo un refresh della pagina).
 * L'onboarding serve solo al primissimo avvio: chi ha già un token ha fatto l'accesso del passo 1, quindi non
 * lo si rimanda all'onboarding anche se non ha premuto «Fine» (o se il flag non è stato salvato).
 */
export function startupState(onboardingCompleted: boolean, token: string | null | undefined): StartupState {
  if (token) return "refresh";
  return onboardingCompleted ? "login" : "onboarding";
}

/** Breakpoint "lg" di Tailwind: da qui in su la barra laterale è una colonna fissa, sotto è un pannello che copre la pagina. */
export const DESKTOP_MIN_WIDTH = 1024;

export function isDesktopViewport(): boolean {
  return typeof window === "undefined" || window.innerWidth >= DESKTOP_MIN_WIDTH;
}
