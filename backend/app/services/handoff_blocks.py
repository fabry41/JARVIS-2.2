"""
Mappa dei file contenuti in un handoff (Blocco 8.1): parser DETERMINISTICO, nessun modello.

Un «handoff» è un documento di testo (di solito Markdown) che contiene il codice di più file, ognuno in un blocco
recintato (```lang … ```). Questo modulo li trova, ne ricava il percorso, e conserva il contenuto IDENTICO a come
sta nel documento (stessi caratteri, stessi fine riga), così può essere riscritto su disco senza passare dal modello.

Contenuto di un blocco = le righe comprese fra la riga di apertura e quella di chiusura del recinto, ciascuna con il
proprio fine riga (compreso l'ultimo). Questo è il testo che si scrive su disco e di cui si calcola lo SHA-256.

Dove si cerca il percorso del file, in quest'ordine (la prima regola che trova un percorso vince)
  1. informazioni sul recinto:  ```python path=backend/app/main.py   |   ```python title="backend/app/main.py"   |   ```backend/app/main.py
  2. l'ultima riga non vuota PRIMA del recinto:  «FILE: x», «### x», «**x**», «`x`», «File: x», «x:»
  3. la prima riga DENTRO il blocco, se è un commento con un percorso:  «# path: x», «// x», «<!-- x -->», «-- x»
Un blocco senza percorso riconoscibile NON viene scartato: resta nella mappa come «senza percorso» (non estraibile
per nome, solo per numero) e produce un avviso. Nessun percorso viene mai indovinato.

Manifest (facoltativo, ma consigliato per gli handoff che produciamo noi): un blocco recintato con lingua
`jarvis-manifest` e dentro JSON  {"version": 1, "files": [{"path": "...", "sha256": "...", "lines": N}]}.
Se c'è, la mappa lo confronta con i blocchi trovati: file mancanti, file in più, hash diversi, righe diverse.
`ok` è vero solo se OGNI file del manifest è presente e identico, e non ci sono blocchi non dichiarati.

Sicurezza dei percorsi: assoluti, con «..», con unità Windows, con byte nulli o caratteri di controllo sono segnati
`unsafe` e non si estraggono mai.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

MANIFEST_LANG = "jarvis-manifest"
MAX_BLOCKS = 500
_FENCE_RE = re.compile(r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)$")
_INFO_PATH_RE = re.compile(r"""(?:path|file|filename|title)\s*=\s*(?:"([^"]+)"|'([^']+)'|(\S+))""", re.IGNORECASE)
_LABEL_PREFIX_RE = re.compile(r"^(?:file|path|percorso|nuovo|sovrascrittura|new|modified|modificato)\s*[:\-–]\s*", re.IGNORECASE)
_PATHISH_RE = re.compile(r"^[\w\-. /\\@+()\[\]]+$")
_HAS_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_KNOWN_NAMES = {"dockerfile", "makefile", "license", "readme", ".env.example", ".gitignore", ".dockerignore"}


@dataclass
class Block:
    index: int                 # numero d'ordine fra i FILE del documento (0, 1, 2…); il manifest non conta (-1)
    path: str | None           # percorso relativo normalizzato, None se non riconosciuto
    language: str
    start_line: int            # riga (1-based) della riga di apertura del recinto
    end_line: int              # riga (1-based) della riga di chiusura (o ultima riga se il recinto non si chiude)
    content: str               # testo identico a quello del documento
    sha256: str = ""
    lines: int = 0
    bytes: int = 0
    path_source: str = ""      # fence | before | inside | ""
    closed: bool = True
    unsafe: str | None = None  # motivo se il percorso non è sicuro
    duplicate_of: int | None = None
    warnings: list[str] = field(default_factory=list)
    heading: str = ""          # ultima riga non vuota prima del recinto (aiuta a capire cos'è un blocco senza percorso)
    first_line: str = ""       # prima riga non vuota del contenuto

    @property
    def extractable(self) -> bool:
        return bool(self.path) and not self.unsafe and self.closed

    def compact(self, detail: bool = True) -> dict[str, Any]:
        """Vista per l'agente: solo ciò che serve, senza campi vuoti o ovvi (una mappa di 90 blocchi deve restare leggibile).
        Con detail=False mancano righe iniziali/finali, hash e linguaggio: bastano a scegliere cosa prelevare."""
        out: dict[str, Any] = {"index": self.index, "lines": self.lines, "bytes": self.bytes}
        if detail:
            out.update({"start_line": self.start_line, "end_line": self.end_line, "sha256": self.sha256})
        if self.path:
            out["path"] = self.path
        if self.language and detail:
            out["language"] = self.language
        if not self.path:
            if self.heading:
                out["heading"] = self.heading
            if self.first_line:
                out["first_line"] = self.first_line
        if not self.closed:
            out["closed"] = False
        if self.unsafe:
            out["unsafe"] = self.unsafe
        if self.duplicate_of is not None:
            out["duplicate_of"] = self.duplicate_of
        extra = [w for w in self.warnings if not w.startswith("nessun percorso riconosciuto")]
        if extra:
            out["warnings"] = extra
        return out

    def public(self) -> dict[str, Any]:
        """Vista senza il contenuto, per la mappa."""
        return {
            "index": self.index, "path": self.path, "language": self.language, "start_line": self.start_line,
            "end_line": self.end_line, "lines": self.lines, "bytes": self.bytes, "sha256": self.sha256,
            "path_source": self.path_source or None, "closed": self.closed, "extractable": self.extractable,
            "unsafe": self.unsafe, "duplicate_of": self.duplicate_of, "warnings": list(self.warnings),
        }


@dataclass
class ManifestCheck:
    present: bool
    ok: bool = False
    problems: list[str] = field(default_factory=list)
    files: int = 0
    matched: int = 0
    error: str | None = None

    def public(self) -> dict[str, Any]:
        return {"present": self.present, "ok": self.ok, "files": self.files, "matched": self.matched,
                "problems": list(self.problems), "error": self.error}


@dataclass
class HandoffMap:
    blocks: list[Block]
    manifest: ManifestCheck
    warnings: list[str]
    total_lines: int

    @property
    def files(self) -> list[Block]:
        return [b for b in self.blocks if b.language != MANIFEST_LANG]

    def public(self) -> dict[str, Any]:
        files = self.files
        return {
            "total_lines": self.total_lines,
            "blocks": [b.public() for b in files],
            "extractable": sum(1 for b in files if b.extractable),
            "without_path": sum(1 for b in files if not b.path),
            "manifest": self.manifest.public(),
            "warnings": list(self.warnings),
        }

    def compact(self, detail: bool = True) -> dict[str, Any]:
        files = self.files
        without = sum(1 for b in files if not b.path)
        out: dict[str, Any] = {
            "total_lines": self.total_lines, "blocks": [b.compact(detail) for b in files],
            "extractable": sum(1 for b in files if b.extractable), "without_path": without,
            "manifest": self.manifest.public(), "warnings": list(self.warnings),
        }
        if without:
            out["note"] = (
                f"{without} blocchi non hanno un percorso nel documento: per prelevarli usa handoff_extract con «indices» e, "
                "se dal contesto (heading, first_line, albero dei file) capisci come si chiamano, «names» {indice: percorso}; "
                "per leggerli usa source_read con «block»."
            )
        return out


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def safe_relative_path(raw: str) -> tuple[str | None, str | None]:
    """(percorso normalizzato, None) oppure (None, motivo). Solo percorsi relativi, senza «..», con «/» come separatore."""
    if not raw or not raw.strip():
        return None, "percorso vuoto"
    text = raw.strip()
    if "\x00" in text or any(ord(c) < 32 for c in text):
        return None, "caratteri di controllo nel percorso"
    text = text.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or text.startswith("~"):
        return None, "percorso assoluto"
    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None, "contiene «..»"
        parts.append(part)
    if not parts:
        return None, "percorso vuoto"
    if len(text) > 400:
        return None, "percorso troppo lungo"
    return "/".join(parts), None


def _clean_candidate(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r"^#{1,6}\s+", "", text)
    text = text.strip()
    for _ in range(2):
        if len(text) >= 4 and text[:2] == "**" and text[-2:] == "**":
            text = text[2:-2].strip()
        elif len(text) >= 2 and text[0] == text[-1] and text[0] in "`'\"*_":
            text = text[1:-1].strip()
    text = _LABEL_PREFIX_RE.sub("", text).strip()
    text = text.rstrip(":").strip()
    for _ in range(2):
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "`'\"*_":
            text = text[1:-1].strip()
    return text


def _looks_like_path(text: str) -> bool:
    if not text or " " in text.strip() and not _HAS_EXT_RE.search(text.strip()):
        return False
    if len(text) > 300 or not _PATHISH_RE.match(text):
        return False
    name = text.replace("\\", "/").rsplit("/", 1)[-1]
    return bool(_HAS_EXT_RE.search(text) or name.lower() in _KNOWN_NAMES)


def _path_from_info(info: str) -> tuple[str, str]:
    """(linguaggio, percorso grezzo) dalla riga di apertura del recinto."""
    info = info.strip()
    m = _INFO_PATH_RE.search(info)
    if m:
        raw = next(g for g in m.groups() if g)
        lang = info[: m.start()].strip().split(" ")[0] if info[: m.start()].strip() else ""
        return lang.strip("{}.").lower(), raw
    tokens = info.split()
    if not tokens:
        return "", ""
    first = tokens[0].strip("{}")
    # ```backend/app/main.py  oppure  ```main.py  (solo il percorso, nessun linguaggio): un linguaggio non contiene «/» né «.»
    if len(tokens) == 1 and ("/" in first or "\\" in first or "." in first.strip(".")) and _looks_like_path(first):
        return "", first
    first = first.lstrip(".")
    lang = first.lower()
    rest = " ".join(tokens[1:])
    if rest and _looks_like_path(_clean_candidate(rest)):
        return lang, _clean_candidate(rest)
    return lang, ""


_SPAN_RE = re.compile(r"`([^`\n]+)`")
_TAIL_OK_RE = re.compile(r"^\s*(?:[—–:(\-]\s*[^`]{0,60})?$")


def _path_from_label(line: str) -> str:
    """Etichette come «### `backend/app/main.py` — NUOVO» o «**`x.py`** (MODIFICATO)»: il percorso è il primo tratto fra
    apici inversi, purché la riga sia un titolo/etichetta (non una frase) e dopo il percorso resti solo una breve coda."""
    text = line.strip()
    body = re.sub(r"^(?:#{1,6}\s+|[-*]\s+)", "", text)
    body = body.replace("**", "").replace("__", "")
    body = _LABEL_PREFIX_RE.sub("", body)
    m = _SPAN_RE.match(body.strip())
    if not m:
        return ""
    candidate = m.group(1).strip()
    if not _looks_like_path(candidate):
        return ""
    tail = body.strip()[m.end():]
    return candidate if _TAIL_OK_RE.match(tail) else ""


def _label_line(lines: list[str], fence_idx: int) -> str:
    i = fence_idx - 1
    while i >= 0 and not lines[i].strip():
        i -= 1
    return lines[i] if i >= 0 else ""


def _path_before(lines: list[str], fence_idx: int) -> str:
    """Ultima riga non vuota prima del recinto, se sembra un'etichetta con un percorso."""
    label = _label_line(lines, fence_idx)
    if not label:
        return ""
    spanned = _path_from_label(label)
    if spanned:
        return spanned
    candidate = _clean_candidate(label)
    return candidate if _looks_like_path(candidate) else ""


_INSIDE_RES = (
    re.compile(r"^\s*(?:#|//|--|;|%)\s*(?:path|file|percorso|filename)?\s*[:=]?\s*(?P<p>\S.*?)\s*$", re.IGNORECASE),
    re.compile(r"^\s*/\*\s*(?:path|file|percorso)?\s*[:=]?\s*(?P<p>\S.*?)\s*\*/\s*$", re.IGNORECASE),
    re.compile(r"^\s*<!--\s*(?:path|file|percorso)?\s*[:=]?\s*(?P<p>\S.*?)\s*-->\s*$", re.IGNORECASE),
)


def _path_inside(first_line: str) -> str:
    """Primo rigo del blocco se è un commento che contiene SOLO un percorso (con prefisso esplicito o con estensione)."""
    for rx in _INSIDE_RES:
        m = rx.match(first_line.rstrip("\r\n"))
        if m:
            candidate = _clean_candidate(m.group("p"))
            if _looks_like_path(candidate) and (("/" in candidate) or _HAS_EXT_RE.search(candidate)):
                return candidate
    return ""


def _parse_manifest(text: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, f"manifest non è JSON valido: {exc}"
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        return None, "manifest senza l'elenco «files»"
    out: list[dict[str, Any]] = []
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            return None, "voce del manifest senza «path»"
        out.append(item)
    return out, None


def _matches(block: Block, sha: str) -> bool:
    """Hash uguale al contenuto, tollerando il solo fine riga finale mancante o in più (tipico di chi calcola l'hash del file)."""
    c = block.content
    variants = {c, c.rstrip("\r\n"), c.rstrip("\r\n") + "\n"}
    return any(sha256_text(v) == sha.lower() for v in variants)


def parse(text: str) -> HandoffMap:
    """Mappa dei blocchi di `text`. Non solleva eccezioni sul contenuto: i problemi diventano avvisi."""
    lines = text.splitlines(keepends=True)
    plain = [ln.rstrip("\r\n") for ln in lines]
    blocks: list[Block] = []
    warnings: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        m = _FENCE_RE.match(plain[i])
        if not m:
            i += 1
            continue
        fence = m.group("fence")
        char, size = fence[0], len(fence)
        info = m.group("info")
        if char == "`" and "`" in info:      # `` `x` `` su una riga: non è un recinto
            i += 1
            continue
        j = i + 1
        closed = False
        while j < n:
            c = re.match(rf"^ {{0,3}}({re.escape(char)}{{{size},}})\s*$", plain[j])
            if c:
                closed = True
                break
            j += 1
        inner = lines[i + 1: j]
        content = "".join(inner)
        language, raw_path = _path_from_info(info)
        source = "fence" if raw_path else ""
        if not raw_path and language != MANIFEST_LANG:
            raw_path = _path_before(plain, i)
            source = "before" if raw_path else ""
        if not raw_path and language != MANIFEST_LANG and inner:
            raw_path = _path_inside(inner[0])
            source = "inside" if raw_path else ""
        block = Block(
            index=-1 if language == MANIFEST_LANG else sum(1 for x in blocks if x.language != MANIFEST_LANG), path=None, language=language or "", start_line=i + 1, end_line=(j + 1 if closed else n),
            content=content, sha256=sha256_text(content), lines=len(inner), bytes=len(content.encode("utf-8")),
            path_source=source, closed=closed,
            heading=_label_line(plain, i).strip()[:100],
            first_line=next((ln.strip()[:100] for ln in inner if ln.strip()), ""),
        )
        if raw_path:
            norm, why = safe_relative_path(raw_path)
            if norm:
                block.path = norm
            else:
                block.unsafe = why
                block.warnings.append(f"percorso «{raw_path}» non utilizzabile: {why}")
        if not closed:
            block.warnings.append("il recinto non si chiude: il blocco può essere incompleto, non lo estraggo")
        if language != MANIFEST_LANG and not block.path and not block.unsafe:
            block.warnings.append("nessun percorso riconosciuto: estraibile solo per numero, non per nome")
        blocks.append(block)
        if len(blocks) >= MAX_BLOCKS:
            warnings.append(f"Troppi blocchi: mi fermo ai primi {MAX_BLOCKS}.")
            break
        i = (j + 1) if closed else n

    seen: dict[str, int] = {}
    for b in blocks:
        if b.language == MANIFEST_LANG or not b.path:
            continue
        if b.path in seen:
            b.duplicate_of = seen[b.path]
            b.warnings.append(f"stesso percorso del blocco {seen[b.path]}: è una versione successiva o un duplicato")
        else:
            seen[b.path] = b.index

    manifest = _check_manifest(blocks)
    return HandoffMap(blocks=blocks, manifest=manifest, warnings=warnings, total_lines=len(lines))


def _check_manifest(blocks: list[Block]) -> ManifestCheck:
    mblocks = [b for b in blocks if b.language == MANIFEST_LANG]
    if not mblocks:
        return ManifestCheck(present=False)
    check = ManifestCheck(present=True)
    if len(mblocks) > 1:
        check.problems.append("più di un manifest: uso il primo")
    entries, error = _parse_manifest(mblocks[0].content)
    if entries is None:
        check.error = error
        check.problems.append(error or "manifest non valido")
        return check
    check.files = len(entries)
    declared: set[str] = set()
    by_path: dict[str, list[Block]] = {}
    for b in blocks:
        if b.language != MANIFEST_LANG and b.path:
            by_path.setdefault(b.path, []).append(b)
    for entry in entries:
        norm, why = safe_relative_path(entry["path"])
        if not norm:
            check.problems.append(f"«{entry['path']}»: percorso non utilizzabile ({why})")
            continue
        declared.add(norm)
        found = by_path.get(norm)
        if not found:
            check.problems.append(f"{norm}: dichiarato nel manifest ma non trovato nel documento")
            continue
        block = found[-1]                   # se c'è più di una versione vale l'ultima
        sha = entry.get("sha256")
        lines = entry.get("lines")
        if isinstance(sha, str) and sha and not _matches(block, sha):
            check.problems.append(f"{norm}: l'hash non coincide con il manifest (contenuto diverso o troncato)")
            continue
        if isinstance(lines, int) and lines != block.lines and not (lines == block.lines - 1 and block.content.endswith("\n\n")):
            check.problems.append(f"{norm}: {block.lines} righe trovate, {lines} dichiarate")
            continue
        if not block.closed:
            check.problems.append(f"{norm}: blocco non chiuso")
            continue
        check.matched += 1
    for path, group in by_path.items():
        if path not in declared:
            check.problems.append(f"{path}: presente nel documento ma non dichiarato nel manifest")
    check.ok = check.matched == check.files and not check.problems
    return check


def select(hmap: HandoffMap, *, paths: list[str] | None = None, indices: list[int] | None = None) -> tuple[list[Block], list[str]]:
    """Blocchi richiesti per percorso o per numero. Un percorso con più versioni dà l'ULTIMA. Restituisce (blocchi, errori)."""
    errors: list[str] = []
    chosen: list[Block] = []
    files = hmap.files
    by_index = {b.index: b for b in files}
    for raw in paths or []:
        norm, why = safe_relative_path(raw)
        if not norm:
            errors.append(f"«{raw}»: {why}")
            continue
        found = [b for b in files if b.path == norm]
        if not found:
            errors.append(f"«{norm}»: nessun blocco con questo percorso")
            continue
        chosen.append(found[-1])
    for idx in indices or []:
        block = by_index.get(idx)
        if block is None:
            errors.append(f"blocco {idx}: non esiste")
            continue
        chosen.append(block)
    unique: dict[int, Block] = {}
    for b in chosen:
        unique[b.index] = b
    return list(unique.values()), errors
