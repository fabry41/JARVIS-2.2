"use client";

import React from "react";
import { Button, Modal } from "@/components/ui/primitives";

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  /** Spiega cosa succede confermando. */
  children: React.ReactNode;
  confirmLabel: string;
  /** `danger` per le azioni che ampliano i permessi o cancellano qualcosa. */
  tone?: "primary" | "danger";
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export default function ConfirmDialog({
  open, title, children, confirmLabel, tone = "primary", busy = false, onConfirm, onCancel,
}: ConfirmDialogProps) {
  return (
    <Modal open={open} onClose={busy ? () => undefined : onCancel} title={title}>
      <div className="text-sm leading-relaxed text-text-secondary">{children}</div>
      <div className="mt-5 flex justify-end gap-2">
        <Button variant="ghost" onClick={onCancel} disabled={busy}>
          Annulla
        </Button>
        <Button
          variant={tone === "danger" ? "outline" : "primary"}
          className={tone === "danger" ? "border-status-error/40 text-status-error hover:bg-status-error/10" : undefined}
          onClick={onConfirm}
          disabled={busy}
        >
          {confirmLabel}
        </Button>
      </div>
    </Modal>
  );
}
