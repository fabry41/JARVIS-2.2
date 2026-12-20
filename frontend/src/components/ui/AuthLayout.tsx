"use client";

import React from "react";
import { MotionConfig, type Variants } from "framer-motion";

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

/** Entrata a cascata dei blocchi di una schermata (logo → titolo → scheda). */
export const authStagger: Variants = {
  hidden: {},
  show: { transition: { staggerChildren: 0.07, delayChildren: 0.04 } },
};

export const authRise: Variants = {
  hidden: { opacity: 0, y: 12 },
  show: { opacity: 1, y: 0, transition: { duration: 0.4, ease: EASE_OUT } },
};

/** Sfondo decorativo: alone indaco, griglia che sfuma ai bordi. Solo CSS, nessun costo a runtime. */
function AuthBackdrop() {
  return (
    <div aria-hidden className="pointer-events-none absolute inset-0 overflow-hidden">
      <div className="absolute left-1/2 top-[-12%] h-[34rem] w-[34rem] -translate-x-1/2 animate-orb-breathe rounded-full bg-[radial-gradient(circle,rgba(99,102,241,0.16),transparent_65%)] blur-2xl" />
      <div className="absolute inset-0 bg-[linear-gradient(rgba(255,255,255,0.035)_1px,transparent_1px),linear-gradient(90deg,rgba(255,255,255,0.035)_1px,transparent_1px)] bg-[size:44px_44px] [mask-image:radial-gradient(ellipse_at_center,black,transparent_72%)]" />
    </div>
  );
}

/**
 * Cornice delle schermate prima dell'app (login, onboarding): sfondo, centratura sicura anche su schermi bassi
 * (m-auto invece di justify-center: se il contenuto è più alto della finestra scorre, non si taglia in alto).
 */
export function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <MotionConfig reducedMotion="user">
      <div className="relative flex min-h-[100dvh] bg-surface px-4 py-10">
        <AuthBackdrop />
        <div className="relative z-10 m-auto flex w-full flex-col items-center">{children}</div>
      </div>
    </MotionConfig>
  );
}
