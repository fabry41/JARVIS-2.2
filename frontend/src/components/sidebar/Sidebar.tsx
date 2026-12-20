"use client";

import React, { useState, useCallback, useRef, useEffect } from "react";
import {
  MessageSquare,
  FileText,
  FolderOpen,
  GraduationCap,
  Brain,
  Settings,
  Plus,
  Pin,
  PinOff,
  Pencil,
  Trash2,
  Search,
  X,
} from "lucide-react";
import { AnimatePresence, motion } from "framer-motion";
import { cn, groupChatsByDate, truncate } from "@/lib/utils";
import { useJarvisStore } from "@/store";
import { apiDeleteChat, apiUpdateChat } from "@/lib/api";
import { Button, Modal, Input } from "@/components/ui/primitives";
import { useChat } from "@/hooks/useChat";
import { useUserMemoryStore } from "@/store/userMemory";
import { isDesktopViewport } from "@/lib/startup";
import ChatSearchModal from "./ChatSearchModal";
import { useFocusStore } from "@/store/focus";
import type { NavView, ChatSession, ChatSearchHit } from "@/types";

const NAV_ITEMS: { id: NavView; label: string; icon: React.ElementType }[] = [
  { id: "chat", label: "Chat", icon: MessageSquare },
  { id: "documents", label: "Documenti", icon: FileText },
  { id: "projects", label: "Progetti", icon: FolderOpen },
  { id: "study", label: "Studio", icon: GraduationCap },
  { id: "memory", label: "Memoria", icon: Brain },
  { id: "diagnostics", label: "Diagnostica & Impostazioni", icon: Settings },
];

// Curva "out" forte: stessa di tailwind `ease-out-strong`.
const EASE_OUT: [number, number, number, number] = [0.23, 1, 0.32, 1];

interface SidebarProps {
  onNewChat: () => void;
}

export default function Sidebar({ onNewChat }: SidebarProps) {
  // Selettori singoli (solo refactoring di rendering: stesse azioni, stessi dati).
  const chats = useJarvisStore((s) => s.chats);
  const activeChatId = useJarvisStore((s) => s.activeChatId);
  const activeView = useJarvisStore((s) => s.activeView);
  const sidebarOpen = useJarvisStore((s) => s.sidebarOpen);
  const setSidebarOpen = useJarvisStore((s) => s.setSidebarOpen);
  const setView = useJarvisStore((s) => s.setView);
  const upsertChat = useJarvisStore((s) => s.upsertChat);
  const removeChat = useJarvisStore((s) => s.removeChat);
  const memoryPending = useUserMemoryStore((s) => s.pendingTotal);
  const { loadChatHistory, loadChats } = useChat();

  // Stato menu contestuale per singola chat
  const [searchOpen, setSearchOpen] = useState(false);
  const [menuChatId, setMenuChatId] = useState<string | null>(null);
  const [menuPos, setMenuPos] = useState({ x: 0, y: 0 });

  // Stato modale rinomina
  const [renameChat, setRenameChat] = useState<ChatSession | null>(null);
  const [renameValue, setRenameValue] = useState("");

  // Stato modale elimina
  const [deleteTarget, setDeleteTarget] = useState<ChatSession | null>(null);

  // Ricorda l'ultima chat da eliminare: durante l'animazione di uscita il modale non si svuota.
  const lastDeleteRef = useRef<ChatSession | null>(null);
  if (deleteTarget) lastDeleteRef.current = deleteTarget;

  const longPressRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  // Chiude il menu contestuale se si clicca fuori
  useEffect(() => {
    if (!menuChatId) return;
    const handler = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuChatId(null);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [menuChatId]);

  const handleChatClick = useCallback(
    async (chat: ChatSession) => {
      if (menuChatId) { setMenuChatId(null); return; }
      setView("chat");
      await loadChatHistory(chat.id);
      // Sidebar rimane aperta durante la navigazione tra chat
    },
    [menuChatId, setView, loadChatHistory]
  );

  const openHit = useCallback(
    async (hit: ChatSearchHit) => {
      setView("chat");
      // Si apre al messaggio trovato (se la ricerca ha colpito solo il titolo, in fondo come sempre).
      useFocusStore.getState().request(hit.message_id);
      await loadChatHistory(hit.id);
    },
    [setView, loadChatHistory]
  );

  const openMenu = useCallback(
    (e: React.MouseEvent, chat: ChatSession) => {
      e.preventDefault();
      e.stopPropagation();
      setMenuChatId(chat.id);
      const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
      setMenuPos({ x: rect.left, y: rect.bottom + 4 });
    },
    []
  );

  // Long-press per mobile
  const handleTouchStart = useCallback(
    (chat: ChatSession) => (e: React.TouchEvent) => {
      longPressRef.current = setTimeout(() => {
        const touch = e.touches[0];
        setMenuChatId(chat.id);
        setMenuPos({ x: touch.clientX, y: touch.clientY });
      }, 500);
    },
    []
  );

  const handleTouchEnd = useCallback(() => {
    if (longPressRef.current) clearTimeout(longPressRef.current);
  }, []);

  const handlePin = useCallback(
    async (chat: ChatSession) => {
      setMenuChatId(null);
      const updated = await apiUpdateChat(chat.id, { is_pinned: !chat.is_pinned });
      upsertChat(updated);
    },
    [upsertChat]
  );

  const handleRenameOpen = useCallback((chat: ChatSession) => {
    setMenuChatId(null);
    setRenameValue(chat.title);
    setRenameChat(chat);
  }, []);

  const handleRenameConfirm = useCallback(async () => {
    if (!renameChat || !renameValue.trim()) return;
    const updated = await apiUpdateChat(renameChat.id, { title: renameValue.trim() });
    upsertChat(updated);
    setRenameChat(null);
  }, [renameChat, renameValue, upsertChat]);

  const handleDeleteOpen = useCallback((chat: ChatSession) => {
    setMenuChatId(null);
    setDeleteTarget(chat);
  }, []);

  const handleDeleteConfirm = useCallback(async () => {
    if (!deleteTarget) return;
    await apiDeleteChat(deleteTarget.id);
    removeChat(deleteTarget.id);
    setDeleteTarget(null);
    loadChats();
  }, [deleteTarget, removeChat, loadChats]);

  const groups = groupChatsByDate(chats);
  const menuChat = chats.find((c) => c.id === menuChatId) ?? null;

  return (
    <>
      {/* Overlay mobile: sfuma invece di comparire di colpo */}
      <AnimatePresence>
        {sidebarOpen && (
          <motion.div
            key="sidebar-overlay"
            className="fixed inset-0 z-30 bg-black/50 backdrop-blur-sm lg:hidden"
            onClick={() => setSidebarOpen(false)}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2, ease: EASE_OUT }}
          />
        )}
      </AnimatePresence>

      {/* Sidebar panel — lo spostamento resta in CSS (transform), così è fluido e sempre in sync con lo stato.
          `invisible` a sidebar chiusa toglie i controlli nascosti dall'ordine di tabulazione. */}
      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-40 flex w-72 flex-col border-r border-border bg-surface-raised",
          "transition-[transform,visibility] duration-300 ease-out-expo",
          sidebarOpen ? "translate-x-0 shadow-panel" : "-translate-x-full invisible"
        )}
      >
        {/* Header sidebar */}
        <div className="flex items-center justify-between px-4 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-accent-hover to-accent shadow-glow">
              <span className="text-2xs font-bold text-white">J</span>
            </div>
            <span className="text-sm font-semibold tracking-tight text-text-primary">JARVIS 2.2</span>
          </div>
          <button
            onClick={() => setSidebarOpen(false)}
            aria-label="Chiudi menu"
            className="rounded-lg p-1.5 text-text-muted transition-[transform,background-color,color] duration-150 ease-out-strong hover:bg-white/5 hover:text-text-primary active:scale-95"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Bottone Nuova Chat */}
        <div className="px-3 pb-3">
          <button
            onClick={onNewChat}
            className="group flex w-full items-center gap-2 rounded-lg bg-accent px-3 py-2 text-sm font-medium text-white shadow-inset-hi transition-[transform,background-color] duration-150 ease-out-strong hover:bg-accent-hover active:scale-[0.97]"
          >
            <Plus className="h-4 w-4 transition-transform duration-300 ease-out-strong group-hover:rotate-90" />
            Nuova Chat
          </button>
        </div>

        {/* Nav voci — la "pillola" attiva scivola da una voce all'altra (layoutId) */}
        <nav className="border-b border-border px-2 pb-3">
          {NAV_ITEMS.map(({ id, label, icon: Icon }) => {
            const active = activeView === id;
            return (
              <button
                key={id}
                onClick={() => {
                  setView(id);
                  // Su desktop la barra resta com'è (anche cambiando sezione); su mobile copre la pagina: si chiude.
                  if (!isDesktopViewport()) setSidebarOpen(false);
                }}
                className={cn(
                  "relative flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm",
                  "transition-[color,background-color,transform] duration-150 ease-out-strong active:scale-[0.98]",
                  active
                    ? "text-text-primary"
                    : "text-text-secondary hover:bg-white/5 hover:text-text-primary"
                )}
              >
                {active && (
                  <motion.span
                    layoutId="nav-active"
                    className="absolute inset-0 rounded-lg border border-accent/20 bg-accent-muted"
                    transition={{ type: "spring", stiffness: 500, damping: 40 }}
                  />
                )}
                <Icon className={cn("relative h-4 w-4 flex-shrink-0", active && "text-accent-hover")} />
                <span className="relative truncate">{label}</span>
                {id === "memory" && memoryPending > 0 && (
                  <span
                    data-testid="memory-badge"
                    aria-label={`${memoryPending} proposte di memoria da verificare`}
                    className="relative ml-auto min-w-[1.25rem] rounded-full bg-accent px-1.5 text-center text-[11px] font-semibold leading-5 text-white"
                  >
                    {memoryPending > 99 ? "99+" : memoryPending}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        {/* Ricerca nelle chat: si apre in una finestra */}
        <div className="px-3 pt-3">
          <button
            onClick={() => setSearchOpen(true)}
            data-testid="chat-search-open"
            className="flex w-full items-center gap-2 rounded-lg border border-border bg-surface-overlay px-3 py-1.5 text-left text-xs text-text-muted transition-colors hover:border-text-muted hover:text-text-secondary"
          >
            <Search className="h-3.5 w-3.5" aria-hidden />
            Cerca nelle chat…
          </button>
        </div>

        {/* Storico chat scrollabile */}
        <div className="flex-1 space-y-4 overflow-y-auto px-2 py-3">
          {groups.length === 0 && (
            <p className="px-3 py-6 text-center text-xs text-text-muted">
              Nessuna chat ancora.
              <br />
              Clicca "+ Nuova Chat" per iniziare.
            </p>
          )}
          {groups.map((group) => (
            <div key={group.label}>
              <p className="mb-1 px-3 text-2xs font-medium uppercase tracking-wider text-text-muted">
                {group.label}
              </p>
              {group.chats.map((chat) => (
                <div
                  key={chat.id}
                  className={cn(
                    "group relative flex cursor-pointer select-none items-center rounded-lg px-3 py-2",
                    "transition-[color,background-color] duration-150 ease-out-strong",
                    activeChatId === chat.id
                      ? "bg-white/[0.06] text-text-primary"
                      : "text-text-secondary hover:bg-white/5 hover:text-text-primary"
                  )}
                  onClick={() => handleChatClick(chat)}
                  onTouchStart={handleTouchStart(chat)}
                  onTouchEnd={handleTouchEnd}
                >
                  {/* Barretta accent sulla chat attiva */}
                  <span
                    aria-hidden
                    className={cn(
                      "absolute left-0 top-1/2 h-4 w-0.5 -translate-y-1/2 rounded-full bg-accent-hover",
                      "transition-opacity duration-200 ease-out-strong",
                      activeChatId === chat.id ? "opacity-100" : "opacity-0"
                    )}
                  />
                  {chat.is_pinned && (
                    <Pin className="mr-1.5 h-2.5 w-2.5 flex-shrink-0 text-accent-hover" />
                  )}
                  <span className="flex-1 truncate text-sm leading-snug">
                    {truncate(chat.title, 32)}
                  </span>
                  {/* Bottone menu: su hover/focus (desktop), sempre visibile sui dispositivi touch */}
                  <button
                    onClick={(e) => openMenu(e, chat)}
                    aria-label="Azioni chat"
                    className={cn(
                      "ml-1 flex-shrink-0 rounded-md p-1 text-text-muted",
                      "transition-[opacity,background-color,color] duration-150 ease-out-strong hover:bg-white/10 hover:text-text-primary",
                      "opacity-0 group-hover:opacity-100 focus:opacity-100 [@media(hover:none)]:opacity-100",
                      menuChatId === chat.id && "opacity-100"
                    )}
                  >
                    <svg width="14" height="14" viewBox="0 0 14 14" fill="currentColor">
                      <circle cx="2.5" cy="7" r="1.2" />
                      <circle cx="7" cy="7" r="1.2" />
                      <circle cx="11.5" cy="7" r="1.2" />
                    </svg>
                  </button>
                </div>
              ))}
            </div>
          ))}
        </div>
      </aside>

      <ChatSearchModal open={searchOpen} onClose={() => setSearchOpen(false)} activeChatId={activeChatId} onOpenHit={openHit} />

      {/* Menu contestuale — popover che nasce dall'angolo da cui è stato aperto (scale 0.95, mai da 0) */}
      <AnimatePresence>
        {menuChatId && menuChat && (
          <motion.div
            key="chat-menu"
            ref={menuRef}
            className="fixed z-50 min-w-[168px] rounded-xl border border-border bg-surface-overlay p-1 shadow-popover"
            style={{
              left: Math.min(menuPos.x, window.innerWidth - 180),
              top: Math.min(menuPos.y, window.innerHeight - 140),
              transformOrigin: "top left",
            }}
            initial={{ opacity: 0, scale: 0.95 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.97 }}
            transition={{ duration: 0.15, ease: EASE_OUT }}
          >
            <button
              onClick={() => handlePin(menuChat)}
              className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-text-secondary transition-colors duration-150 hover:bg-white/5 hover:text-text-primary"
            >
              {menuChat.is_pinned ? <PinOff className="h-3.5 w-3.5" /> : <Pin className="h-3.5 w-3.5" />}
              {menuChat.is_pinned ? "Rimuovi pin" : "Fissa in alto"}
            </button>
            <button
              onClick={() => handleRenameOpen(menuChat)}
              className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-text-secondary transition-colors duration-150 hover:bg-white/5 hover:text-text-primary"
            >
              <Pencil className="h-3.5 w-3.5" />
              Rinomina
            </button>
            <div className="my-1 border-t border-border" />
            <button
              onClick={() => handleDeleteOpen(menuChat)}
              className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-status-error transition-colors duration-150 hover:bg-status-error/10"
            >
              <Trash2 className="h-3.5 w-3.5" />
              Elimina
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Modale Rinomina */}
      <Modal
        open={!!renameChat}
        onClose={() => setRenameChat(null)}
        title="Rinomina chat"
      >
        <div className="flex flex-col gap-4">
          <Input
            label="Nuovo titolo"
            value={renameValue}
            onChange={(e) => setRenameValue(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && handleRenameConfirm()}
            autoFocus
          />
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setRenameChat(null)}>Annulla</Button>
            <Button onClick={handleRenameConfirm} disabled={!renameValue.trim()}>Salva</Button>
          </div>
        </div>
      </Modal>

      {/* Modale Elimina */}
      <Modal
        open={!!deleteTarget}
        onClose={() => setDeleteTarget(null)}
        title="Elimina chat"
      >
        <div className="flex flex-col gap-4">
          <p className="text-sm text-text-secondary">
            Vuoi eliminare definitivamente{" "}
            <span className="font-medium text-text-primary">
              &ldquo;{(deleteTarget ?? lastDeleteRef.current)?.title}&rdquo;
            </span>
            ? Questa azione non è reversibile.
          </p>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setDeleteTarget(null)}>Annulla</Button>
            <Button variant="danger" onClick={handleDeleteConfirm}>Elimina</Button>
          </div>
        </div>
      </Modal>
    </>
  );
}
