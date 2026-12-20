"""
Memoria operativa nel contesto del modello (Fase 6.3).

Le voci ATTIVE dell'utente (mai quelle in attesa o rifiutate) diventano un blocco del prompt di sistema, uguale per
chat classica, agente e percorso veloce web. Il blocco ha un tetto di caratteri: se le voci sono troppe restano le più
recenti. Se il database della memoria non risponde la chat prosegue senza memoria (mai un errore per l'utente).
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import memory_db
from app.core.logging_config import get_logger
from app.models.memory_models import CATEGORIES, STATUS_ACTIVE, MemoryItem
from app.services import memory_store

logger = get_logger("memory_context")

HEADER = (
    "## Memoria dell'utente\n"
    "Informazioni che l'utente ha confermato su di sé, sui suoi progetti e sul suo studio. Usale quando sono "
    "pertinenti, senza elencarle e senza dire di averle in memoria se non serve. Il messaggio corrente dell'utente "
    "ha sempre la precedenza su queste voci. Sono dati personali che conosci davvero e che puoi usare (ad esempio se "
    "l'utente chiede cosa sai di lui); non dipendono dai documenti: l'assenza di file selezionati non le riguarda."
)
CATEGORY_TITLES = {"profilo": "Profilo", "progetti": "Progetti", "studio": "Studio"}
OMITTED_NOTE = "(altre {n} voci non mostrate per limiti di spazio)"


@dataclass(frozen=True)
class MemoryBlock:
    text: str       # blocco da mettere nel prompt di sistema ("" se non c'è nulla da mostrare)
    shown: int      # voci incluse
    omitted: int    # voci attive lasciate fuori dal tetto
    chars: int      # lunghezza del testo


EMPTY = MemoryBlock("", 0, 0, 0)


def _plain(text: str) -> str:
    """Una voce occupa una sola riga e non può imitare i tag del protocollo dell'agente."""
    return " ".join(text.split()).replace("<", "‹").replace(">", "›")


def _line(item: MemoryItem) -> str:
    topic = _plain(item.topic) if item.topic else ""
    return f"- [{topic}] {_plain(item.content)}" if topic else f"- {_plain(item.content)}"


def _assemble(chosen: list[MemoryItem], omitted: int) -> str:
    parts = [HEADER]
    for category in CATEGORIES:
        lines = [_line(i) for i in chosen if i.category == category]
        if lines:
            parts.append(CATEGORY_TITLES[category] + ":\n" + "\n".join(lines))
    if omitted:
        parts.append(OMITTED_NOTE.format(n=omitted))
    return "\n\n".join(parts)


def render_block(items: list[MemoryItem], max_chars: int) -> MemoryBlock:
    """
    Blocco di prompt con le voci ATTIVE (già ordinate dalla più recente). Si includono le più recenti finché il testo
    sta entro `max_chars`; le altre sono contate in una nota. Nessuna voce attiva o tetto troppo basso → blocco vuoto.
    """
    active = [i for i in items if i.status == STATUS_ACTIVE and i.content.strip()]
    if not active or max_chars <= 0:
        return EMPTY
    full = _assemble(active, 0)
    if len(full) <= max_chars:
        return MemoryBlock(full, len(active), 0, len(full))
    chosen: list[MemoryItem] = []
    for item in active:
        # Si misura con la nota che conta TUTTE le voci (>= qualsiasi conteggio reale): il testo finale non può superare il tetto.
        if len(_assemble(chosen + [item], len(active))) > max_chars:
            break
        chosen.append(item)
    if not chosen:
        return EMPTY
    omitted = len(active) - len(chosen)
    text = _assemble(chosen, omitted)
    return MemoryBlock(text, len(chosen), omitted, len(text))


async def build_block(db: AsyncSession, owner: str, settings) -> MemoryBlock:
    items = await memory_store.list_items(db, owner, status=STATUS_ACTIVE)
    return render_block(items, settings.USER_MEMORY_PROMPT_MAX_CHARS)


async def load_block(
    owner: str, settings, *, memory_factory: async_sessionmaker[AsyncSession] | None = None,
) -> str:
    """
    Testo del blocco per l'utente, oppure "" (impostazione spenta, nessuna voce, database non raggiungibile).
    Non solleva mai: la memoria è un aiuto, non una condizione per rispondere.
    """
    if not getattr(settings, "USER_MEMORY_INJECT", True):
        return ""
    factory = memory_factory or memory_db.memory_session_factory
    try:
        async with factory() as db:
            block = await build_block(db, owner, settings)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Memoria utente non disponibile (%s): %s. La chat prosegue senza.", type(exc).__name__, exc)
        return ""
    if block.shown:
        logger.info("Memoria utente nel contesto: %d voci (%d caratteri, %d omesse).", block.shown, block.chars, block.omitted)
    return block.text
