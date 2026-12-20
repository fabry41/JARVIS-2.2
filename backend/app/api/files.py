"""Download e cancellazione dei file generati da JARVIS (Fase 9.12). Solo il proprietario li vede."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.services import generated_files as gf

router = APIRouter(prefix="/files", tags=["files"])


@router.get("/{file_id}")
async def download(file_id: str, username: str = Depends(require_auth)) -> Response:
    stored = gf.store_for(get_settings()).get(username, file_id)
    if stored is None:
        raise HTTPException(404, "File non trovato o scaduto.")
    return Response(
        content=stored.path.read_bytes(), media_type=stored.mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(stored.name)}", "Cache-Control": "private, no-store",
                 "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/{file_id}", status_code=204, response_model=None)
async def remove(file_id: str, username: str = Depends(require_auth)) -> Response:
    if not gf.store_for(get_settings()).delete(username, file_id):
        raise HTTPException(404, "File non trovato o scaduto.")
    return Response(status_code=204)
