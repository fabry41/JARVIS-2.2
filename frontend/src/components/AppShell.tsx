"use client";

import React, { useEffect, useRef, useState } from "react";
import { Brain, Menu } from "lucide-react";
import { motion } from "framer-motion";
import { useJarvisStore } from "@/store";
import Sidebar from "@/components/sidebar/Sidebar";
import ChatView from "@/components/chat/ChatView";
import MemoryInspector from "@/components/chat/MemoryInspector";
import DiagnosticsView from "@/components/diagnostics/DiagnosticsView";
import DocumentsView from "@/components/documents/DocumentsView";
import ProjectsView from "@/components/projects/ProjectsView";
import ToolsStatusChip from "@/components/projects/ToolsStatusChip";
import StudyView from "@/components/study/StudyView";
import MemoryView from "@/components/memory/MemoryView";
import MemoryProposalToast from "@/components/memory/MemoryProposalToast";
import { usePendingMemoryPoll } from "@/hooks/usePendingMemoryPoll";
import { useChat } from "@/hooks/useChat";
import { useRunReattach } from "@/hooks/useRunReattach";
import { useOpenChatFromNotification } from "@/hooks/useOpenChatFromNotification";
import { setTokenProvider } from "@/lib/api";

// Larghezza sidebar in px — deve corrispondere al w-72 (288px) della sidebar
const SIDEBAR_WIDTH = 288;

export default function AppShell() {
  // Selettori singoli: il componente si ridisegna solo quando cambia ciò che usa davvero.
  const activeView = useJarvisStore((s) => s.activeView);
  const sidebarOpen = useJarvisStore((s) => s.sidebarOpen);
  const token = useJarvisStore((s) => s.token);
  const activeChatId = useJarvisStore((s) => s.activeChatId);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const toggleSidebar = useJarvisStore((s) => s.toggleSidebar);
  const { loadChats, restoreActiveChat, loadChatHistory } = useChat();
  const restoredRef = useRef(false);
  usePendingMemoryPoll(!!token, activeView === "memory");
  useOpenChatFromNotification(!!token, (id) => { useJarvisStore.getState().setView("chat"); void loadChatHistory(id); });
  useRunReattach(!!token, loadChats); // iPhone di nuovo in primo piano: riallinea la chat all'esecuzione rimasta viva sul server

  useEffect(() => {
    if (!token) return;
    setTokenProvider(() => token);
    loadChats();
    // Dopo un refresh: rilegge i messaggi della chat in cui si era (una sola volta per avvio).
    if (!restoredRef.current) {
      restoredRef.current = true;
      restoreActiveChat();
    }
  }, [token, loadChats, restoreActiveChat]);

  const handleNewChat = () => {
    const store = useJarvisStore.getState();
    store.setActiveChat(null);
    store.setMessages([]);
    store.setView("chat");
  };

  const viewTitle: Record<string, string> = {
    chat: "Chat",
    documents: "Documenti",
    projects: "Progetti",
    study: "Studio",
    memory: "Memoria",
    diagnostics: "Diagnostica & Impostazioni",
  };

  return (
    // 100dvh = altezza reale visibile (su mobile esclude barra indirizzi e tastiera); h-full è il ripiego.
    // overflow-clip, a differenza di overflow-hidden, non permette nemmeno lo scorrimento da codice:
    // niente più header e chat spinti fuori dallo schermo.
    <div
      className="relative flex h-full w-full overflow-clip bg-surface"
      style={{ height: "100dvh" }}
    >
      {/* Alone indaco molto tenue in alto: dà profondità senza rubare attenzione ai contenuti */}
      <div
        aria-hidden
        className="pointer-events-none absolute inset-x-0 top-0 h-72 bg-[radial-gradient(60%_100%_at_50%_0%,rgba(99,102,241,0.07),transparent)]"
      />

      {/* Sidebar drawer */}
      <Sidebar onNewChat={handleNewChat} />

      {/* Main content — su desktop si sposta a destra quando la sidebar è aperta.
          Su mobile la sidebar è un drawer sopra i contenuti (con overlay), quindi nessuno spostamento. */}
      <div
        className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-clip transition-[margin-left] duration-300 ease-out-expo lg:ml-[var(--sidebar-w)]"
        style={{ "--sidebar-w": `${sidebarOpen ? SIDEBAR_WIDTH : 0}px` } as React.CSSProperties}
      >
        {/* Header (vetro smerigliato) */}
        <header className="relative z-10 flex flex-shrink-0 items-center gap-3 border-b border-border bg-surface/70 px-4 py-3 backdrop-blur-xl">
          <button
            onClick={toggleSidebar}
            className="rounded-lg p-1.5 text-text-muted transition-[transform,background-color,color] duration-150 ease-out-strong hover:bg-white/5 hover:text-text-primary active:scale-95"
            aria-label={sidebarOpen ? "Chiudi menu" : "Apri menu"}
          >
            <Menu className="h-5 w-5" />
          </button>
          {/* Il titolo cambia con una micro-transizione: entra dal basso di 4px */}
          <motion.span
            key={activeView}
            className="text-sm font-semibold tracking-tight text-text-primary"
            initial={{ opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.2, ease: [0.23, 1, 0.32, 1] }}
          >
            {viewTitle[activeView] ?? "JARVIS"}
          </motion.span>
          <div className="ml-auto flex items-center gap-2">
            <ToolsStatusChip />
          </div>
          {activeView === "chat" && activeChatId && (
            <button
              onClick={() => setMemoryOpen(true)}
              className="rounded-lg p-1.5 text-text-muted transition-[transform,background-color,color] duration-150 ease-out-strong hover:bg-white/5 hover:text-text-primary active:scale-95"
              aria-label="Memoria della chat"
              title="Memoria della chat"
            >
              <Brain className="h-5 w-5" />
            </button>
          )}
        </header>
        <MemoryProposalToast />
        <MemoryInspector open={memoryOpen} chatId={activeChatId} onClose={() => setMemoryOpen(false)} />

        {/* Vista attiva */}
        <main className="min-h-0 flex-1 overflow-clip">
          {activeView === "chat" && <ChatView />}
          {activeView === "documents" && <DocumentsView />}
          {activeView === "projects" && <ProjectsView />}
          {activeView === "study" && <StudyView />}
          {activeView === "memory" && <MemoryView />}
          {activeView === "diagnostics" && <DiagnosticsView />}
        </main>
      </div>
    </div>
  );
}
