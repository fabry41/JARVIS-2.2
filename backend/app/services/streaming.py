"""
Streaming della risposta del modello verso l'interfaccia (Fase 5, Blocco 5.5b).

`ToolCallGate` decide, frammento per frammento, quanto del testo si può mostrare SUBITO senza far vedere all'utente il
protocollo degli strumenti. Il testo di un turno è o una risposta finale oppure «testo + <tool_call>…»: il gate lascia
passare il testo e si ferma davanti a qualunque inizio di blocco di chiamata. Sono trattenuti:
  - un suffisso che potrebbe essere l'inizio di un tag (`<`, `<to`, `< tool_c`…): si rilascia appena è chiaro che non lo è;
  - TUTTO il turno se comincia con `{` o con un recinto ``` (potrebbe essere una chiamata «nuda» in JSON): in quel caso
    il testo compare solo nell'evento canonico di fine turno.
Il gate è solo un'ottimizzazione di presentazione: la decisione vera (risposta o chiamata) resta di `parse_reply`.
"""
from __future__ import annotations

import re

_MARKER = re.compile(r"<\s*(?:tool_call|toolcall|tool-call|[a-z]+_function_call|function_call)", re.IGNORECASE)
_CANDIDATES = ("<tool_call", "<toolcall", "<tool-call", "<function_call", "<dots_function_call")
_MAX_PARTIAL = 200  # `<` + spazi + prefisso: oltre non è più un tag (i tag reali hanno al massimo qualche spazio)


class ToolCallGate:
    def __init__(self) -> None:
        self._buf = ""
        self._sent = 0
        self.blocked = False   # trovato l'inizio di un tag di chiamata: da qui in poi niente più testo
        self.hold_all = False  # il turno potrebbe essere una chiamata nuda: niente testo provvisorio

    @property
    def emitted(self) -> str:
        return self._buf[: self._sent]

    def feed(self, chunk: str) -> str:
        """Restituisce il testo che si può mostrare ora (può essere vuoto)."""
        if not chunk or self.blocked:
            return ""
        self._buf += chunk
        if self.hold_all:
            return ""
        if self._sent == 0:
            head = self._buf.lstrip()
            if head.startswith("{") or head.startswith("`"):
                self.hold_all = True
                return ""
        marker = _MARKER.search(self._buf, self._sent)
        if marker:
            self.blocked = True
            out = self._buf[self._sent: marker.start()]
            self._sent = marker.start()
            return out
        pos = self._buf.rfind("<", self._sent)
        if pos >= 0:
            tail = self._buf[pos:]
            norm = re.sub(r"\s+", "", tail).lower()
            if len(tail) <= _MAX_PARTIAL and any(c.startswith(norm) for c in _CANDIDATES):
                out = self._buf[self._sent: pos]
                self._sent = pos
                return out
        out = self._buf[self._sent:]
        self._sent = len(self._buf)
        return out
