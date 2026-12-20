import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import type { ChatSession } from "@/types";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export type ChatGroup = {
  label: string;
  chats: ChatSession[];
};

/**
 * Raggruppa le sessioni chat in "Oggi", "Ieri", "Ultimi 7 giorni", "Prima".
 * Le pinnate arrivano già in cima dall'API, quindi le inseriamo come gruppo separato.
 */
export function groupChatsByDate(chats: ChatSession[]): ChatGroup[] {
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const startOfYesterday = new Date(startOfToday.getTime() - 86_400_000);
  const startOf7Days = new Date(startOfToday.getTime() - 6 * 86_400_000);

  const pinned: ChatSession[] = [];
  const today: ChatSession[] = [];
  const yesterday: ChatSession[] = [];
  const week: ChatSession[] = [];
  const older: ChatSession[] = [];

  for (const chat of chats) {
    if (chat.is_pinned) { pinned.push(chat); continue; }
    const d = new Date(chat.updated_at);
    if (d >= startOfToday) today.push(chat);
    else if (d >= startOfYesterday) yesterday.push(chat);
    else if (d >= startOf7Days) week.push(chat);
    else older.push(chat);
  }

  const groups: ChatGroup[] = [];
  if (pinned.length) groups.push({ label: "📌 Fissate", chats: pinned });
  if (today.length) groups.push({ label: "Oggi", chats: today });
  if (yesterday.length) groups.push({ label: "Ieri", chats: yesterday });
  if (week.length) groups.push({ label: "Ultimi 7 giorni", chats: week });
  if (older.length) groups.push({ label: "Prima", chats: older });
  return groups;
}

export function truncate(str: string, maxLen: number): string {
  return str.length <= maxLen ? str : str.slice(0, maxLen - 1) + "…";
}

export function formatTime(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit" });
}
