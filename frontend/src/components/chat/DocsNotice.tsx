"use client";

import React from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, FileText, Search, X } from "lucide-react";
import { useJarvisStore } from "@/store";
import { cn } from "@/lib/utils";

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

/**
 * Avviso sopra il composer sull'uso dei documenti nell'ultima risposta (nessun documento scelto,
 * nessun passaggio pertinente, ricerca non disponibile) o su un errore nel salvare la scelta.
 * Si può chiudere; sparisce da solo alla domanda successiva.
 */
export default function DocsNotice() {
  const notice = useJarvisStore((s) => s.docsNotice);
  const setDocsNotice = useJarvisStore((s) => s.setDocsNotice);
  const queries = useJarvisStore((s) => s.searchQueries);
  const isError = notice?.kind === "error" || notice?.kind === "unavailable";

  return (
    <AnimatePresence initial={false}>
      {queries.length > 0 && (
        <motion.div
          key="search-queries"
          className="overflow-hidden px-3 sm:px-4"
          initial={{ opacity: 0, height: 0 }}
          animate={{ opacity: 1, height: "auto" }}
          exit={{ opacity: 0, height: 0 }}
          transition={{ duration: 0.2, ease: EASE_OUT }}
        >
          <div
            aria-label="Parole chiave cercate nei documenti"
            className="mb-2 flex flex-wrap items-center gap-1.5 text-2xs text-text-muted"
          >
            <Search className="h-3 w-3 flex-shrink-0" aria-hidden />
            <span>Ho cercato:</span>
            {queries.map((q) => (
              <span key={q} className="rounded-full border border-white/5 bg-surface-raised px-2 py-0.5 text-text-secondary">
                {q}
              </span>
            ))}
          </div>
        </motion.div>
      )}
      {notice && (
        <motion.div
          key="docs-notice"
          role={isError ? "alert" : "status"}
          className="overflow-hidden px-3 sm:px-4"
          initial={{ opacity: 0, height: 0 }}
          animate={{ opacity: 1, height: "auto" }}
          exit={{ opacity: 0, height: 0 }}
          transition={{ duration: 0.2, ease: EASE_OUT }}
        >
          <div
            className={cn(
              "mb-2 flex items-start gap-2 rounded-xl border px-3 py-2 text-xs leading-relaxed",
              isError
                ? "border-status-warn/20 bg-status-warn/10 text-status-warn"
                : "border-white/5 bg-surface-raised text-text-secondary"
            )}
          >
            {isError ? (
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
            ) : (
              <FileText className="mt-0.5 h-3.5 w-3.5 flex-shrink-0 text-text-muted" />
            )}
            <span className="flex-1">{notice.message}</span>
            <button
              onClick={() => setDocsNotice(null)}
              aria-label="Chiudi avviso"
              className="flex-shrink-0 rounded p-0.5 opacity-70 transition-[opacity,transform] duration-150 ease-out-strong hover:opacity-100 active:scale-90"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
