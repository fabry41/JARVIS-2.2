"use client";

import React, { useEffect, useState } from "react";
import { Button, Input, Modal, Select, Textarea, modalFooterClass } from "@/components/ui/primitives";
import { CATEGORY_META, cleanLength, draftProblem, outcomeNotice } from "@/lib/userMemory";
import { useUserMemoryStore } from "@/store/userMemory";
import { USER_MEMORY_CATEGORIES, type UserMemoryCategory, type UserMemoryConflictMode, type UserMemoryItem } from "@/types";
import ConflictDialog from "./ConflictDialog";
import type { MemoryFailure } from "@/lib/userMemory";

interface Props {
  open: boolean;
  /** Voce da modificare (attiva o proposta); null = nuova voce. */
  item: UserMemoryItem | null;
  /** Categoria preselezionata per una nuova voce. */
  defaultCategory: UserMemoryCategory;
  onClose: () => void;
  /** Chiamata a salvataggio riuscito, con l'eventuale frase sull'esito. */
  onSaved: (notice: string | null) => void;
}

const ERROR_TEXT: Record<string, string> = {
  duplicate: "C'è già una voce uguale a questa.",
  secret: "Sembra contenere una password o una chiave: non la salvo.",
  limit_reached: "Hai raggiunto il numero massimo di voci. Elimina qualcosa per aggiungerne altre.",
};

export default function MemoryEditorModal({ open, item, defaultCategory, onClose, onSaved }: Props) {
  const maxChars = useUserMemoryStore((s) => s.maxItemChars);
  const create = useUserMemoryStore((s) => s.create);
  const update = useUserMemoryStore((s) => s.update);
  const [category, setCategory] = useState<UserMemoryCategory>(defaultCategory);
  const [content, setContent] = useState("");
  const [topic, setTopic] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState<UserMemoryItem | null>(null);

  useEffect(() => {
    if (!open) return;
    setCategory(item?.category ?? defaultCategory);
    setContent(item?.content ?? "");
    setTopic(item?.topic ?? "");
    setError(null);
    setConflict(null);
    setSaving(false);
  }, [open, item, defaultCategory]);

  const meta = CATEGORY_META[category];
  const length = cleanLength(content);
  const tooLong = length > maxChars;

  async function save(mode: UserMemoryConflictMode) {
    const problem = draftProblem(content, maxChars);
    if (problem) {
      setError(problem);
      return;
    }
    setSaving(true);
    setError(null);
    const cleanTopic = topic.trim();
    const result = item
      ? await update(item.id, { category, content, topic: cleanTopic || null }, mode)
      : await create({ category, content, topic: cleanTopic || null }, mode);
    setSaving(false);
    if (result.ok) {
      setConflict(null);
      onSaved(outcomeNotice(result.outcome));
      return;
    }
    handleFailure(result.failure);
  }

  function handleFailure(failure: MemoryFailure) {
    if (failure.code === "conflict" && failure.conflictsWith) {
      setConflict(failure.conflictsWith);
      return;
    }
    setConflict(null);
    setError(ERROR_TEXT[failure.code] ?? failure.message);
  }

  return (
    <>
      <Modal open={open && !conflict} onClose={saving ? () => undefined : onClose} title={item ? "Modifica voce" : "Aggiungi memoria"}>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            void save("ask");
          }}
        >
          <Select label="Categoria" value={category} onChange={(e) => setCategory(e.target.value as UserMemoryCategory)}>
            {USER_MEMORY_CATEGORIES.map((c) => (
              <option key={c} value={c}>{CATEGORY_META[c].label}</option>
            ))}
          </Select>
          <p className="-mt-1 text-xs text-text-muted">{meta.hint}</p>
          <Textarea
            label="Cosa deve ricordare JARVIS"
            rows={4}
            value={content}
            placeholder={meta.placeholder}
            onChange={(e) => setContent(e.target.value)}
            autoFocus
          />
          <p data-testid="char-counter" className={tooLong ? "text-right text-xs text-status-error" : "text-right text-xs text-text-muted"}>
            {length} / {maxChars}
          </p>
          <Input label="Argomento (facoltativo)" value={topic} placeholder={meta.topicPlaceholder} maxLength={80} onChange={(e) => setTopic(e.target.value)} />
          {error && (
            <p role="alert" className="rounded-lg border border-status-error/30 bg-status-error/5 px-3 py-2 text-xs text-status-error">
              {error}
            </p>
          )}
          <div className={`${modalFooterClass} flex justify-end gap-2`} data-testid="modal-footer">
            <Button type="button" variant="ghost" disabled={saving} onClick={onClose}>Annulla</Button>
            <Button type="submit" disabled={saving || tooLong}>{saving ? "Salvo…" : "Salva"}</Button>
          </div>
        </form>
      </Modal>
      <ConflictDialog
        open={open && !!conflict}
        existing={conflict}
        incoming={content.split(/\s+/).filter(Boolean).join(" ")}
        busy={saving}
        onChoose={(mode) => void save(mode)}
        onCancel={() => setConflict(null)}
      />
    </>
  );
}
