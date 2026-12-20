"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Bell, BellOff, Loader2 } from "lucide-react";
import { Button, Card, SectionLabel } from "@/components/ui/primitives";
import { apiPushStatus, apiPushTest, type PushStatus } from "@/lib/api";
import { PUSH_REASON_TEXT, currentSubscription, deviceLabel, disablePush, enablePush, pushSupport } from "@/lib/push";

/** Impostazioni → Notifiche: attiva/disattiva gli avvisi su questo dispositivo e invia una prova. */
export default function PushPanel() {
  const [status, setStatus] = useState<PushStatus | null>(null);
  const [here, setHere] = useState(false);            // questo dispositivo è già registrato
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const support = pushSupport();

  const refresh = useCallback(async () => {
    try {
      setStatus(await apiPushStatus());
      setHere((await currentSubscription()) !== null);
    } catch {
      setStatus(null);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const toggle = async () => {
    setBusy(true);
    setMessage(null);
    if (here) {
      await disablePush();
      setMessage("Notifiche disattivate su questo dispositivo.");
    } else {
      const res = await enablePush(deviceLabel());
      setMessage(res.ok ? "Notifiche attivate. Premi «Invia prova» per controllare." : res.message);
    }
    await refresh();
    setBusy(false);
  };

  const test = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const { delivered, hint } = await apiPushTest();
      setMessage(delivered > 0 ? "Prova inviata: guarda il telefono." : `Nessun dispositivo ha ricevuto la prova.${hint ? " " + hint : ""}`);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Invio non riuscito.");
    }
    setBusy(false);
  };

  const serverOff = status !== null && !status.enabled;
  return (
    <Card className="flex flex-col gap-3 p-5" data-testid="push-panel">
      <SectionLabel>Notifiche</SectionLabel>
      <p className="text-sm text-text-secondary">
        JARVIS ti avvisa quando finisce un lavoro o ha bisogno di un permesso mentre l&apos;app è in background.
        {status?.devices.length ? ` Dispositivi attivi: ${status.devices.length}.` : ""}
      </p>
      {!support.ok && <p className="text-sm text-amber-300" data-testid="push-reason">{PUSH_REASON_TEXT[support.reason]}</p>}
      {serverOff && <p className="text-sm text-amber-300">Le notifiche sono disattivate sul server (PUSH_ENABLED=false).</p>}
      <div className="flex flex-wrap gap-2">
        <Button onClick={toggle} disabled={busy || serverOff || (!support.ok && !here)} variant={here ? "outline" : "primary"} className="gap-2" data-testid="push-toggle">
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : here ? <BellOff className="h-4 w-4" /> : <Bell className="h-4 w-4" />}
          {here ? "Disattiva su questo dispositivo" : "Attiva notifiche"}
        </Button>
        <Button variant="ghost" onClick={test} disabled={busy || !status?.devices.length} data-testid="push-test">Invia prova</Button>
      </div>
      {message && <p className="text-sm text-text-secondary" role="status">{message}</p>}
    </Card>
  );
}
