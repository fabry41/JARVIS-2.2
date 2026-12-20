"use client";

import React from "react";
import { MotionConfig, motion } from "framer-motion";
import { GraduationCap } from "lucide-react";

interface PlaceholderViewProps {
  icon: React.ElementType;
  title: string;
  description: string;
  phase: string;
}

function PlaceholderView({ icon: Icon, title, description, phase }: PlaceholderViewProps) {
  return (
    <MotionConfig reducedMotion="user">
      <div className="relative flex h-full flex-col items-center justify-center overflow-hidden px-6 text-center">
        {/* Alone indaco dietro l'icona */}
        <div
          aria-hidden
          className="pointer-events-none absolute left-1/2 top-1/2 h-80 w-80 -translate-x-1/2 -translate-y-[60%] rounded-full bg-[radial-gradient(circle,rgba(99,102,241,0.12),transparent_65%)] blur-2xl"
        />

        <motion.div
          className="relative z-10 flex flex-col items-center gap-5"
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.4, ease: [0.23, 1, 0.32, 1] }}
        >
          <div className="flex h-16 w-16 items-center justify-center rounded-2xl border border-white/10 bg-gradient-to-b from-surface-overlay to-surface-raised shadow-panel">
            <Icon className="h-7 w-7 text-accent-hover" />
          </div>
          <div>
            <h2 className="text-lg font-semibold tracking-tight text-text-primary">{title}</h2>
            <p className="mx-auto mt-1.5 max-w-xs text-sm leading-relaxed text-text-secondary">{description}</p>
          </div>
          <span className="inline-flex items-center gap-2 rounded-full border border-white/5 bg-surface-raised px-3 py-1 text-xs text-text-muted">
            <span className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-accent" />
            {phase}
          </span>
        </motion.div>
      </div>
    </MotionConfig>
  );
}

export function StudyView() {
  return (
    <PlaceholderView
      icon={GraduationCap}
      title="Studio"
      description="Canvas node-graph con LightRAG, generazione quiz e flashcard 3D dai tuoi documenti."
      phase="Fase 7 — LightRAG"
    />
  );
}
