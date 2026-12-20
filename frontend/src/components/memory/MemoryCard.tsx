"use client";

import React from "react";
import { Pencil, Trash2 } from "lucide-react";
import { relativeDate } from "@/lib/userMemory";
import type { UserMemoryItem } from "@/types";

interface Props {
  item: UserMemoryItem;
  busy: boolean;
  onEdit: (item: UserMemoryItem) => void;
  onDelete: (item: UserMemoryItem) => void;
}

export default function MemoryCard({ item, busy, onEdit, onDelete }: Props) {
  return (
    <li
      data-testid="memory-card"
      className="group flex items-start gap-3 rounded-xl border border-border bg-surface-raised px-4 py-3 transition-colors hover:border-border-strong"
    >
      <div className="min-w-0 flex-1">
        {item.topic && (
          <span className="mb-1 inline-block rounded-full bg-accent/10 px-2 py-0.5 text-[11px] font-medium text-accent-hover">
            {item.topic}
          </span>
        )}
        <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-text-primary">{item.content}</p>
        <p className="mt-1.5 text-xs text-text-muted">
          {item.source === "reflection" ? "Dedotta dalle conversazioni" : "Aggiunta da te"} · {relativeDate(item.updated_at)}
        </p>
      </div>
      <div className="flex shrink-0 gap-1 opacity-100 transition-opacity sm:opacity-0 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100">
        <button
          type="button"
          aria-label="Modifica voce"
          disabled={busy}
          onClick={() => onEdit(item)}
          className="rounded-md p-1.5 text-text-muted transition-colors hover:bg-white/5 hover:text-text-primary disabled:opacity-40"
        >
          <Pencil className="h-4 w-4" />
        </button>
        <button
          type="button"
          aria-label="Elimina voce"
          disabled={busy}
          onClick={() => onDelete(item)}
          className="rounded-md p-1.5 text-text-muted transition-colors hover:bg-status-error/10 hover:text-status-error disabled:opacity-40"
        >
          <Trash2 className="h-4 w-4" />
        </button>
      </div>
    </li>
  );
}
