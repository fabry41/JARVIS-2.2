"use client";

import React, { useState, useEffect, useRef, useCallback } from "react";
import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import {
  Settings,
  Activity,
  Download,
  Upload,
  RefreshCw,
  Loader2,
  CheckCircle2,
  XCircle,
  AlertTriangle,
} from "lucide-react";
import { Button, Input, Textarea, Card, SectionLabel, StatusBadge, Meter } from "@/components/ui/primitives";
import { useJarvisStore } from "@/store";
import DecisionPanel from "@/components/diagnostics/DecisionPanel";
import PushPanel from "@/components/diagnostics/PushPanel";
import SavedToolsPanel from "@/components/diagnostics/SavedToolsPanel";
import AutomationsPanel from "@/components/diagnostics/AutomationsPanel";
import { apiBase, apiDiagnostics, createLogsWebSocket } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { DiagnosticsResponse, TabDiagnostics } from "@/types";

const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

// ---------------------------------------------------------------------------
// Tab Impostazioni
// ---------------------------------------------------------------------------
function SettingsTab() {
  const { settings, updateSettings } = useJarvisStore();
  const [local, setLocal] = useState(settings);
  const [saved, setSaved] = useState(false);

  const handleSave = useCallback(() => {
    updateSettings(local);
    setSaved(true);
    setTimeout(() => setSaved(false), 2000);
  }, [local, updateSettings]);

  return (
    <div className="flex flex-col gap-4">
      <Card className="flex flex-col gap-4 p-5">
        <SectionLabel>OmniRoute</SectionLabel>
        <Input
          label="URL OmniRoute"
          value={local.omnirouteUrl}
          onChange={(e) => setLocal((s) => ({ ...s, omnirouteUrl: e.target.value }))}
          placeholder="http://localhost:11500"
        />
        <Input
          label="API Key"
          type="password"
          value={local.omnirouteApiKey}
          onChange={(e) => setLocal((s) => ({ ...s, omnirouteApiKey: e.target.value }))}
          placeholder="sk-..."
        />
      </Card>

      <Card className="flex flex-col gap-4 p-5">
        <SectionLabel>Comportamento IA</SectionLabel>
        <Textarea
          label="System Prompt"
          value={local.systemPrompt}
          onChange={(e) => setLocal((s) => ({ ...s, systemPrompt: e.target.value }))}
          rows={5}
          placeholder="Sei JARVIS, un assistente IA personale…"
        />
      </Card>

      <PushPanel />

      <SavedToolsPanel />
      <AutomationsPanel />

      <div className="flex items-center gap-3">
        <Button onClick={handleSave}>Salva impostazioni</Button>
        <AnimatePresence>
          {saved && (
            <motion.span
              key="saved"
              role="status"
              className="flex items-center gap-1.5 text-xs text-status-ok"
              initial={{ opacity: 0, x: -6 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.18, ease: EASE_OUT }}
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              Salvato
            </motion.span>
          )}
        </AnimatePresence>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tab Diagnostica
// ---------------------------------------------------------------------------
interface LogEntry {
  level: string;
  logger: string;
  message: string;
  ts: number;
}

function DiagnosticsTab() {
  const { token } = useJarvisStore();
  const [diag, setDiag] = useState<DiagnosticsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [wsConnected, setWsConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const logsBoxRef = useRef<HTMLDivElement>(null);

  // Auto-scroll console log: si muove SOLO il riquadro dei log. scrollIntoView farebbe scorrere anche
  // i contenitori overflow-hidden sopra (header e shell), spostando tutta la pagina verso l'alto.
  useEffect(() => {
    const box = logsBoxRef.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [logs]);

  // WebSocket log in real-time
  useEffect(() => {
    if (!token) return;
    const ws = createLogsWebSocket(
      token,
      (entry) => {
        setLogs((prev) => [...prev.slice(-199), entry]);
      },
      () => setWsConnected(false)
    );
    ws.onopen = () => setWsConnected(true);
    wsRef.current = ws;
    return () => ws.close();
  }, [token]);

  const runDiagnostics = useCallback(async () => {
    setLoading(true);
    try {
      const result = await apiDiagnostics();
      setDiag(result);
    } catch {
      setDiag(null);
    } finally {
      setLoading(false);
    }
  }, []);

  // Carica i diagnostics al mount
  useEffect(() => { runDiagnostics(); }, [runDiagnostics]);

  const svcLevel = (
    s: DiagnosticsResponse["services"][keyof DiagnosticsResponse["services"]]
  ): "ok" | "warn" | "error" => {
    if (s.status === "ok") return "ok";
    if (s.status === "degraded") return "warn";
    return "error";
  };

  const logLevelStyle = (level: string) => {
    if (level === "ERROR" || level === "CRITICAL") return "bg-status-error/10 text-status-error";
    if (level === "WARNING") return "bg-status-warn/10 text-status-warn";
    return "bg-white/5 text-text-muted";
  };

  return (
    <div className="flex flex-col gap-4">
      {/* Stato servizi */}
      <Card className="p-5">
        <div className="mb-4 flex items-center justify-between">
          <SectionLabel>Stato servizi</SectionLabel>
          <Button variant="ghost" size="sm" onClick={runDiagnostics} disabled={loading}>
            {loading ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            Esegui System Test
          </Button>
        </div>

        {diag ? (
          <div className="flex flex-col">
            {[
              { name: "Backend FastAPI", level: "ok" as const },
              {
                name: "Database SQLite",
                level: (diag.database.status === "ok" ? "ok" : "error") as "ok" | "error",
              },
              { name: "Qdrant", level: svcLevel(diag.services.qdrant) },
              { name: "SearxNG", level: svcLevel(diag.services.searxng) },
              { name: "OmniRoute", level: svcLevel(diag.services.omniroute) },
            ].map(({ name, level }, i) => (
              <motion.div
                key={name}
                className="flex items-center justify-between border-b border-white/5 py-2.5 last:border-b-0"
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.25, ease: EASE_OUT, delay: i * 0.04 }}
              >
                <span className="text-sm text-text-secondary">{name}</span>
                <StatusBadge status={level} />
              </motion.div>
            ))}

            {/* Hardware */}
            <div className="mt-4 grid grid-cols-1 gap-4 border-t border-white/5 pt-4 sm:grid-cols-2">
              <Meter
                label="RAM"
                value={diag.hardware.ram_percent}
                detail={`${diag.hardware.ram_used_mb.toFixed(0)} MB usati su ${diag.hardware.ram_total_mb.toFixed(0)} MB`}
              />
              <Meter label="CPU" value={diag.hardware.cpu_percent} />
            </div>
          </div>
        ) : !loading ? (
          <p className="flex items-center gap-1.5 text-xs text-status-error">
            <XCircle className="h-3.5 w-3.5" />
            Impossibile recuperare la diagnostica
          </p>
        ) : null}
      </Card>

      {/* Gemini Decision 1: motore decisionale del router */}
      <DecisionPanel />

      {/* Console log live */}
      <Card className="overflow-hidden">
        <div className="flex items-center justify-between border-b border-white/5 px-4 py-2.5">
          <SectionLabel>Log FastAPI (live)</SectionLabel>
          <div className="flex items-center gap-2">
            <div
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                wsConnected ? "animate-pulse-dot bg-status-ok" : "bg-text-muted"
              )}
            />
            <span className="text-2xs text-text-muted">
              {wsConnected ? "Connesso" : "Disconnesso"}
            </span>
            <button
              onClick={() => setLogs([])}
              className="rounded px-2 py-0.5 text-2xs text-text-muted transition-[background-color,color,transform] duration-150 ease-out-strong hover:bg-white/5 hover:text-text-secondary active:scale-95"
            >
              Pulisci
            </button>
          </div>
        </div>
        <div ref={logsBoxRef} className="h-56 overflow-y-auto bg-surface-sunken p-3 font-mono text-2xs">
          {logs.length === 0 ? (
            <p className="italic text-text-muted">In attesa di eventi WARNING+…</p>
          ) : (
            logs.map((entry, i) => (
              <div key={i} className="flex items-baseline gap-2 py-0.5 leading-5">
                <span className="flex-shrink-0 text-text-muted">
                  {new Date(entry.ts * 1000).toLocaleTimeString("it-IT")}
                </span>
                <span
                  className={cn(
                    "w-16 flex-shrink-0 rounded px-1 text-center font-semibold",
                    logLevelStyle(entry.level)
                  )}
                >
                  {entry.level}
                </span>
                <span className="flex-shrink-0 text-text-muted">{entry.logger}</span>
                <span className="break-all text-text-secondary">{entry.message}</span>
              </div>
            ))
          )}
        </div>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tab Backup
// ---------------------------------------------------------------------------
function BackupTab() {
  const { token } = useJarvisStore();
  const [importing, setImporting] = useState(false);
  const [exportMsg, setExportMsg] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleExport = useCallback(async () => {
    if (!token) return;
    try {
      const res = await fetch(
        `${apiBase()}/backup/export`,
        { headers: { Authorization: `Bearer ${token}` } }
      );
      if (!res.ok) throw new Error("Export non riuscito");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `jarvis-backup-${new Date().toISOString().slice(0, 10)}.zip`;
      a.click();
      URL.revokeObjectURL(url);
      setExportMsg("Backup esportato con successo.");
      setTimeout(() => setExportMsg(""), 3000);
    } catch {
      setExportMsg("Errore durante l'esportazione. L'endpoint sarà disponibile in una fase successiva.");
      setTimeout(() => setExportMsg(""), 4000);
    }
  }, [token]);

  const handleImportFile = useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const file = e.target.files?.[0];
      if (!file || !token) return;
      setImporting(true);
      try {
        const formData = new FormData();
        formData.append("file", file);
        const res = await fetch(
          `${apiBase()}/backup/import`,
          {
            method: "POST",
            headers: { Authorization: `Bearer ${token}` },
            body: formData,
          }
        );
        if (!res.ok) throw new Error("Import non riuscito");
        alert("Dati importati con successo. Ricarica la pagina.");
      } catch {
        alert("Errore durante l'importazione. L'endpoint sarà disponibile in una fase successiva.");
      } finally {
        setImporting(false);
        e.target.value = "";
      }
    },
    [token]
  );

  return (
    <div className="flex flex-col gap-4">
      <Card className="flex flex-col gap-4 p-5">
        <div className="flex items-start gap-3">
          <div className="flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-lg border border-accent/20 bg-accent-muted">
            <Download className="h-4 w-4 text-accent-hover" />
          </div>
          <div>
            <SectionLabel>Esporta dati</SectionLabel>
            <p className="mt-1 text-xs leading-relaxed text-text-muted">
              Scarica un archivio .zip con database SQLite, vettori Qdrant e impostazioni.
            </p>
          </div>
        </div>
        <Button variant="outline" onClick={handleExport} className="w-full gap-2">
          <Download className="h-4 w-4" />
          Esporta Dati Sistema (.zip)
        </Button>
        <AnimatePresence initial={false}>
          {exportMsg && (
            <motion.p
              key="msg"
              role="status"
              className="flex items-center gap-1.5 overflow-hidden text-xs text-text-secondary"
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              transition={{ duration: 0.2, ease: EASE_OUT }}
            >
              <AlertTriangle className="h-3.5 w-3.5 flex-shrink-0 text-status-warn" />
              {exportMsg}
            </motion.p>
          )}
        </AnimatePresence>
      </Card>

      <Card className="flex flex-col gap-4 p-5">
        <div className="flex items-start gap-3">
          <div className="flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-lg border border-white/10 bg-white/5">
            <Upload className="h-4 w-4 text-text-secondary" />
          </div>
          <div>
            <SectionLabel>Importa dati</SectionLabel>
            <p className="mt-1 text-xs leading-relaxed text-text-muted">
              Ripristina da un backup .zip precedentemente esportato da JARVIS.
            </p>
          </div>
        </div>
        <Button
          variant="outline"
          onClick={() => fileInputRef.current?.click()}
          disabled={importing}
          className="w-full gap-2"
        >
          {importing ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Upload className="h-4 w-4" />
          )}
          {importing ? "Importazione…" : "Importa Dati"}
        </Button>
        <input
          ref={fileInputRef}
          type="file"
          accept=".zip"
          className="hidden"
          onChange={handleImportFile}
        />
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Vista principale Diagnostica & Impostazioni
// ---------------------------------------------------------------------------
const TABS: { id: TabDiagnostics; label: string; icon: React.ElementType }[] = [
  { id: "settings", label: "Impostazioni", icon: Settings },
  { id: "diagnostics", label: "Diagnostica", icon: Activity },
  { id: "backup", label: "Backup", icon: Download },
];

export default function DiagnosticsView() {
  const [activeTab, setActiveTab] = useState<TabDiagnostics>("settings");

  return (
    <MotionConfig reducedMotion="user">
      <div className="flex h-full flex-col overflow-hidden">
        {/* Tab bar: la sottolineatura scivola da una scheda all'altra (layoutId) */}
        <div role="tablist" aria-label="Sezioni" className="flex gap-1 border-b border-white/5 px-4 pt-3 sm:px-6">
          {TABS.map(({ id, label, icon: Icon }) => {
            const active = activeTab === id;
            return (
              <button
                key={id}
                role="tab"
                id={`tab-${id}`}
                aria-selected={active}
                aria-controls={`panel-${id}`}
                onClick={() => setActiveTab(id)}
                className={cn(
                  "relative flex items-center gap-1.5 rounded-t-md px-3 pb-2.5 pt-1 text-sm",
                  "transition-[color,background-color] duration-150 ease-out-strong",
                  active ? "text-text-primary" : "text-text-muted hover:text-text-secondary"
                )}
              >
                <Icon className={cn("h-3.5 w-3.5 transition-colors duration-150", active && "text-accent-hover")} />
                {label}
                {active && (
                  <motion.span
                    layoutId="diag-tab"
                    className="absolute inset-x-1 -bottom-px h-0.5 rounded-full bg-accent"
                    transition={{ duration: 0.25, ease: EASE_OUT }}
                  />
                )}
              </button>
            );
          })}
        </div>

        {/* Contenuto tab: dissolvenza breve tra le schede */}
        <div className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">
          <div className="mx-auto w-full max-w-2xl">
            <AnimatePresence mode="wait" initial={false}>
              <motion.div
                key={activeTab}
                role="tabpanel"
                id={`panel-${activeTab}`}
                aria-labelledby={`tab-${activeTab}`}
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -4 }}
                transition={{ duration: 0.16, ease: EASE_OUT }}
              >
                {activeTab === "settings" && <SettingsTab />}
                {activeTab === "diagnostics" && <DiagnosticsTab />}
                {activeTab === "backup" && <BackupTab />}
              </motion.div>
            </AnimatePresence>
          </div>
        </div>
      </div>
    </MotionConfig>
  );
}
