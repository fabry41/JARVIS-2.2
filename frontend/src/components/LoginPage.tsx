"use client";

import React, { useState, useCallback } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Loader2, XCircle } from "lucide-react";
import { Input, Button, Card } from "@/components/ui/primitives";
import { AuthLayout, authRise, authStagger } from "@/components/ui/AuthLayout";
import { ThinkingOrb } from "@/components/chat/ThinkingOrb";
import { useJarvisStore } from "@/store";
import { apiLogin } from "@/lib/api";

export default function LoginPage() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const setAuth = useJarvisStore((s) => s.setAuth);

  const handleLogin = useCallback(async () => {
    if (!username.trim() || !password.trim()) {
      setError("Inserisci username e password.");
      return;
    }
    setError("");
    setLoading(true);
    try {
      const resp = await apiLogin(username.trim(), password);
      setAuth(resp.access_token, username.trim());
    } catch {
      setError("Credenziali non valide o backend non raggiungibile.");
    } finally {
      setLoading(false);
    }
  }, [username, password, setAuth]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === "Enter") handleLogin();
    },
    [handleLogin]
  );

  return (
    <AuthLayout>
      <motion.div className="w-full max-w-sm" variants={authStagger} initial="hidden" animate="show">
        {/* Logo: la sfera di JARVIS, che si accende mentre si verifica l'accesso */}
        <motion.div variants={authRise} className="mb-8 flex flex-col items-center gap-5">
          <ThinkingOrb size="lg" active={loading} />
          <div className="text-center">
            <h1 className="text-2xl font-semibold tracking-tight text-text-primary">JARVIS 2.2</h1>
            <p className="mt-1 text-sm text-text-secondary">Accedi per continuare</p>
          </div>
        </motion.div>

        {/* Form */}
        <motion.div variants={authRise}>
          <Card className="flex flex-col gap-4 p-6 shadow-panel">
            <Input
              label="Username"
              placeholder="admin"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              onKeyDown={handleKeyDown}
              autoFocus
              autoComplete="username"
            />
            <Input
              label="Password"
              type="password"
              placeholder="••••••••"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              onKeyDown={handleKeyDown}
              autoComplete="current-password"
            />

            {/* L'errore si apre e si chiude in altezza: il pulsante sotto scivola, non salta */}
            <AnimatePresence initial={false}>
              {error && (
                <motion.div
                  key="error"
                  role="alert"
                  className="overflow-hidden"
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  exit={{ opacity: 0, height: 0 }}
                  transition={{ duration: 0.2, ease: [0.23, 1, 0.32, 1] }}
                >
                  <p className="flex items-center gap-1.5 rounded-lg border border-status-error/20 bg-status-error/10 px-3 py-2 text-xs text-status-error">
                    <XCircle className="h-3.5 w-3.5 flex-shrink-0" />
                    {error}
                  </p>
                </motion.div>
              )}
            </AnimatePresence>

            <Button size="lg" className="mt-1 w-full" onClick={handleLogin} disabled={loading}>
              {loading ? <Loader2 className="h-4 w-4 animate-spin" aria-label="Accesso in corso" /> : "Accedi"}
            </Button>
          </Card>
        </motion.div>

        <motion.p variants={authRise} className="mt-6 text-center text-2xs text-text-muted">
          Assistente personale · locale e privato
        </motion.p>
      </motion.div>
    </AuthLayout>
  );
}
