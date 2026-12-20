"use client";

import React from "react";
import { Check, Pencil, X } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { confidenceLabel } from "@/lib/userMemory";
import type { UserMemoryItem } from "@/types";

interface Props {
  item: UserMemoryItem;
  busy: boolean;
  onApprove: (item: UserMemoryItem) => void;
  onReject: (item: UserMemoryItem) => void;
  onEdit: (item: UserMemoryItem) => void;
}

export default function ProposalCard({ item, busy, onApprove, onReject, onEdit }: Props) {
  const conf = confidenceLabel(item.confidence);
  return (
    <li data-testid="proposal-card" className="rounded-xl border border-accent/30 bg-accent/5 px-4 py-3">
      {item.topic && (
        <span className="mb-1 inline-block rounded-full bg-accent/10 px-2 py-0.5 text-[11px] font-medium text-accent-hover">
          {item.topic}
        </span>
      )}
      <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-text-primary">{item.content}</p>
      {item.supersedes_content && (
        <p data-testid="supersedes" className="mt-2 rounded-lg border border-status-warn/30 bg-status-warn/5 px-3 py-2 text-xs text-text-secondary">
          <span className="font-medium text-status-warn">Sostituirà:</span> {item.supersedes_content}
        </p>
      )}
      {item.evidence && <p className="mt-2 text-xs italic text-text-muted">«{item.evidence}»</p>}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {conf && <span className="text-xs text-text-muted">{conf.label}</span>}
        <span className="flex-1" />
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => onEdit(item)} aria-label="Modifica proposta">
          <Pencil className="h-3.5 w-3.5" /> Modifica
        </Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => onReject(item)}>
          <X className="h-3.5 w-3.5" /> Ignora
        </Button>
        <Button size="sm" disabled={busy} onClick={() => onApprove(item)}>
          <Check className="h-3.5 w-3.5" /> {item.supersedes_content ? "Approva e sostituisci" : "Approva"}
        </Button>
      </div>
    </li>
  );
}
