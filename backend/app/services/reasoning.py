"""
Separazione tra ragionamento e risposta dei modelli "reasoning".

I modelli che ragionano consegnano il pensiero in due modi:
  1. in un campo a parte del delta SSE (`reasoning_content`, oppure `reasoning`), con `content` vuoto;
  2. dentro `content`, racchiuso tra tag (`<think>…</think>`, `<thinking>…</thinking>`, ecc.).

JARVIS leggeva solo `content`: nel caso 1 la risposta restava vuota, nel caso 2 il pensiero finiva in chat
e nel database. Questo modulo separa i due flussi mentre lo stream arriva (anche quando un tag è spezzato
tra due chunk), così al frontend arriva il pensiero come evento a parte e nel database va solo la risposta.

Nessuna dipendenza dal resto dell'app: solo funzioni pure, facili da testare.
"""
from __future__ import annotations

import re
from typing import Any

# Tag riconosciuti (minuscolo). Il tag di apertura deve stare all'inizio della risposta.
REASONING_TAGS = ("think", "thinking", "reasoning", "thought")

_OPEN_RE = re.compile(r"<(" + "|".join(REASONING_TAGS) + r")>", re.IGNORECASE)
_OPEN_TAGS = tuple(f"<{t}>" for t in REASONING_TAGS)

# Campi del delta che contengono il ragionamento, in ordine di priorità.
REASONING_FIELDS = ("reasoning_content", "reasoning")


def _could_start_open_tag(text: str) -> bool:
    """True se `text` (già senza spazi iniziali) è l'inizio incompleto di un tag di apertura, es. '<thi'."""
    low = text.lower()
    return any(tag.startswith(low) and len(low) < len(tag) for tag in _OPEN_TAGS)


def _partial_suffix_len(buf: str, closing: str) -> int:
    """Lunghezza del più lungo suffisso di `buf` che è l'inizio di `closing` (da trattenere in attesa del resto)."""
    low = buf.lower()
    for n in range(min(len(closing) - 1, len(buf)), 0, -1):
        if closing.startswith(low[-n:]):
            return n
    return 0


class ReasoningSplitter:
    """
    Separa in streaming il ragionamento dalla risposta quando il pensiero è dentro `content`.

    feed(text) -> (reasoning, answer): il testo da mostrare come ragionamento e quello da mostrare come risposta.
    flush() va chiamato a fine stream per rilasciare ciò che era stato trattenuto in attesa di un tag completo.
    """

    def __init__(self) -> None:
        self._buf = ""
        self._mode = "start"        # start = non ancora deciso | reasoning = dentro un tag | answer = testo normale
        self._closing = ""

    def feed(self, text: str) -> tuple[str, str]:
        if not text:
            return "", ""
        reasoning_parts: list[str] = []
        answer_parts: list[str] = []

        if self._mode == "answer":
            return "", text

        self._buf += text
        progressed = True
        while progressed:
            progressed = False
            if self._mode == "start":
                stripped = self._buf.lstrip()
                if not stripped:
                    break                                   # solo spazi: si aspetta altro testo
                m = _OPEN_RE.match(stripped)
                if m:
                    self._mode = "reasoning"
                    self._closing = f"</{m.group(1).lower()}>"
                    self._buf = stripped[m.end():]
                    progressed = True
                elif _could_start_open_tag(stripped):
                    break                                   # forse sta arrivando '<think>': si trattiene
                else:
                    self._mode = "answer"
                    answer_parts.append(stripped)
                    self._buf = ""
            elif self._mode == "reasoning":
                idx = self._buf.lower().find(self._closing)
                if idx >= 0:
                    reasoning_parts.append(self._buf[:idx])
                    self._buf = self._buf[idx + len(self._closing):]
                    self._mode = "start"                    # dopo il pensiero può esserci la risposta o un altro blocco
                    progressed = True
                else:
                    hold = _partial_suffix_len(self._buf, self._closing)
                    emit = self._buf[: len(self._buf) - hold]
                    if emit:
                        reasoning_parts.append(emit)
                    self._buf = self._buf[len(self._buf) - hold:]
            # mode "answer" non rientra mai nel ciclo: il buffer è già stato svuotato

        return "".join(reasoning_parts), "".join(answer_parts)

    def flush(self) -> tuple[str, str]:
        """Rilascia il testo trattenuto. Un tag rimasto aperto vale come ragionamento; un '<thi' isolato come risposta."""
        buf, mode = self._buf, self._mode
        self._buf, self._mode = "", "answer"
        if mode == "reasoning":
            return buf, ""
        if mode == "start" and buf.strip():
            return "", buf.lstrip()
        return "", ""


def strip_reasoning(text: str) -> str:
    """
    Toglie i blocchi di ragionamento da un testo completo (cronologia già salvata, titolo generato…).
    Se dopo la pulizia non resterebbe nulla, restituisce il testo originale: meglio un messaggio con
    il pensiero che un messaggio vuoto, che molte API rifiutano.
    """
    if not text:
        return text
    splitter = ReasoningSplitter()
    _, answer = splitter.feed(text)
    _, tail = splitter.flush()
    cleaned = (answer + tail).strip()
    return cleaned or text


def reasoning_from_delta(delta: dict[str, Any]) -> str:
    """Il ragionamento consegnato in un campo a parte del delta (`reasoning_content` o `reasoning`)."""
    for key in REASONING_FIELDS:
        value = delta.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def transform_chunk(chunk: dict[str, Any], splitter: ReasoningSplitter) -> tuple[dict[str, Any] | None, str, str]:
    """
    Elabora un chunk SSE di OmniRoute.

    Restituisce (chunk_da_inoltrare, risposta, ragionamento):
    - chunk_da_inoltrare: il chunk senza ragionamento (identico all'originale se non c'era nulla da togliere),
      oppure None se dopo la pulizia non resta niente da inoltrare;
    - risposta: testo di risposta contenuto nel chunk (da salvare nel database);
    - ragionamento: testo di pensiero estratto (da inviare come evento a parte).
    """
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return chunk, "", ""                                 # es. chunk con solo `usage`: passa invariato
    choice = choices[0]
    delta = choice.get("delta")
    if not isinstance(delta, dict):
        return chunk, "", ""

    raw_content = delta.get("content") if isinstance(delta.get("content"), str) else ""
    field_reasoning = reasoning_from_delta(delta)
    tag_reasoning, answer = splitter.feed(raw_content)
    reasoning = field_reasoning + tag_reasoning

    has_reasoning_fields = any(k in delta for k in REASONING_FIELDS)
    if not has_reasoning_fields and answer == raw_content:
        return chunk, answer, reasoning                      # niente da togliere: si inoltra l'originale

    new_delta = {k: v for k, v in delta.items() if k not in REASONING_FIELDS and k != "content"}
    if answer:
        new_delta["content"] = answer
    if not answer and not new_delta and not choice.get("finish_reason"):
        return None, answer, reasoning                       # chunk fatto solo di pensiero: non serve inoltrarlo
    new_chunk = {**chunk, "choices": [{**choice, "delta": new_delta}, *choices[1:]]}
    return new_chunk, answer, reasoning
