"use client";

import React from "react";
import { Modal } from "@/components/ui/primitives";
import DigestPanel from "./DigestPanel";

interface DigestModalProps {
  open: boolean;
  onClose: () => void;
  /** Percorso già noto (pulsante «Digest» di una fonte): salta la scelta e mostra subito stato e stima. */
  presetPath?: string | null;
  presetLabel?: string;
  title?: string;
  /** Solo lettura (documenti): niente «Avvia Digest». */
  readOnly?: boolean;
}

/** Digest di una fonte workspace in una modale (nei documenti il Digest sta dentro «Approfondisci», accanto alla Mappa). */
export default function DigestModal({ open, onClose, presetPath = null, presetLabel, title = "Digest della fonte", readOnly = false }: DigestModalProps) {
  return (
    <Modal open={open} onClose={onClose} title={title} wide>
      <DigestPanel open={open} onClose={onClose} presetPath={presetPath} presetLabel={presetLabel} readOnly={readOnly} />
    </Modal>
  );
}
