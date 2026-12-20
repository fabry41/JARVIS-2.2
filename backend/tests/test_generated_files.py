"""Fase 9.12: file e immagini generati nelle risposte (rendering, archivio, tool, download)."""
from __future__ import annotations

import base64
import io
import json
import time
import zipfile

import httpx
import pytest

from app.core.config import Settings
from app.core.dependencies import require_auth
from app.main import app
from app.services import generated_files as gf, image_gen
from tests.test_local_tools import make_runtime

pytestmark = pytest.mark.asyncio

MD = "# Titolo\n\nUn paragrafo con **grassetto**.\n\n- uno\n- due\n\n1. primo\n2. secondo\n\n```\ncodice()\n```\n\n## Seconda\n\ntesto"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")


def test_safe_names():
    assert gf.safe_name("../../etc/passwd") == "passwd"
    assert gf.safe_name("a b\\c:d?.pdf").endswith(".pdf")
    assert gf.safe_zip_path("src\\main.py") == "src/main.py"
    for bad in ("../x", "/abs", "C:/x", "", "a/../../b"):
        with pytest.raises(gf.FileError):
            gf.safe_zip_path(bad)


def test_renderers_produce_valid_files():
    from docx import Document
    from pptx import Presentation

    d = Document(io.BytesIO(gf.render("docx", MD, "t", None, 10**7)))
    assert any(p.text == "Titolo" for p in d.paragraphs) and any(p.text == "uno" for p in d.paragraphs)
    p = Presentation(io.BytesIO(gf.render("pptx", MD, "t", None, 10**7)))
    assert len(p.slides) == 2 and p.slides[0].shapes.title.text == "Titolo"
    assert gf.render("pdf", MD, "t", None, 10**7).startswith(b"%PDF")
    assert gf.render("md", MD, "t", None, 10**7) == MD.encode()


def test_zip_is_safe_and_limited():
    data = gf.render("zip", "", "z", [{"name": "src/a.py", "content": "x=1"}, {"name": "b.txt", "content": "ciao"}], 10**6)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.namelist() == ["src/a.py", "b.txt"] and z.read("b.txt") == b"ciao"
    with pytest.raises(gf.FileError):
        gf.render("zip", "", "z", [{"name": "../x", "content": "1"}], 10**6)
    with pytest.raises(gf.FileError):
        gf.render("zip", "", "z", [{"name": "a", "content": "1"}, {"name": "a", "content": "2"}], 10**6)
    with pytest.raises(gf.FileError):
        gf.render("zip", "", "z", [{"name": "a", "content": "x" * 100}], 10)
    with pytest.raises(gf.FileError):
        gf.render("zip", "", "z", [], 10**6)


def test_store_owner_expiry_and_cleanup(tmp_path):
    store = gf.GeneratedStore(str(tmp_path / "g"), 30, 1000)
    f = store.save("ann", "a.txt", b"ciao")
    assert store.get("ann", f.id).size == 4
    assert store.get("bob", f.id) is None and store.get("ann", "../x") is None
    with pytest.raises(gf.FileError):
        store.save("ann", "big.txt", b"x" * 2000)
    with pytest.raises(gf.FileError):
        store.save("ann", "e.txt", b"")
    assert store.cleanup(now=time.time() + 29 * 86400) == 0 and store.get("ann", f.id)
    assert store.cleanup(now=time.time() + 31 * 86400) == 1
    assert store.get("ann", f.id) is None and not (tmp_path / "g" / f.id).exists()
    g = store.save("ann", "b.txt", b"x")
    assert store.delete("ann", g.id) and not store.delete("ann", g.id)


async def test_file_create_tool(tmp_path):
    rt = make_runtime(tmp_path, GENERATED_DIR=str(tmp_path / "gen"))
    res = await rt.call("file_create", {"name": "../relazione.docx", "content": MD}, actor="giovanni")
    assert not res.is_error and res.data["file"]["name"] == "relazione.docx" and res.data["file"]["kind"] == "file"
    assert gf.store_for(rt.settings).get("giovanni", res.data["file"]["id"]).size > 1000
    bad = await rt.call("file_create", {"name": "x.exe", "content": "a"}, actor="giovanni")
    assert bad.is_error and bad.code == "invalid_format"
    empty = await rt.call("file_create", {"name": "x.txt", "content": "  "}, actor="giovanni")
    assert empty.is_error and empty.code == "invalid_arguments"
    z = await rt.call("file_create", {"name": "p.zip", "files": [{"name": "../x", "content": "1"}]}, actor="giovanni")
    assert z.is_error and z.code == "file_error"
    rt.close()


async def test_image_gen_parses_responses_and_errors():
    s = Settings(_env_file=None, IMAGE_MODEL="img-1")

    def factory(handler):
        return lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gw")

    seen = {}

    def ok(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    raw, ext, mime = await image_gen.generate("un gatto", s, client_factory=factory(ok))
    assert raw == PNG and ext == "png" and mime == "image/png" and seen["model"] == "img-1" and seen["prompt"] == "un gatto"

    def by_url(request):
        if request.url.path == "/img.png":
            return httpx.Response(200, content=PNG)
        return httpx.Response(200, json={"data": [{"url": "http://gw/img.png"}]})

    assert (await image_gen.generate("x y z", s, client_factory=factory(by_url)))[1] == "png"
    for handler, text in (
        (lambda r: httpx.Response(500, json={"error": {"message": "boom"}}), "HTTP 500"),
        (lambda r: httpx.Response(200, json={"data": []}), "nessuna immagine"),
        (lambda r: httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"non immagine").decode()}]}), "PNG, JPEG"),
    ):
        with pytest.raises(image_gen.ImageError, match=text):
            await image_gen.generate("x y z", s, client_factory=factory(handler))
    with pytest.raises(image_gen.ImageError, match="IMAGE_MODEL"):
        await image_gen.generate("x y z", Settings(_env_file=None))


async def test_image_tool_without_model_refuses(tmp_path):
    rt = make_runtime(tmp_path, GENERATED_DIR=str(tmp_path / "gen"))
    res = await rt.call("image_generate", {"prompt": "un gatto rosso"}, actor="giovanni")
    assert res.is_error and res.code == "image_not_configured"
    rt.close()


async def test_download_and_delete_endpoint(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, GENERATED_DIR=str(tmp_path / "gen"))
    monkeypatch.setattr("app.api.files.get_settings", lambda: settings)
    stored = gf.store_for(settings).save("giovanni", "nota è.txt", "ciao".encode(), kind="file")
    user = {"v": "giovanni"}
    app.dependency_overrides[require_auth] = lambda: user["v"]
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            r = await c.get(f"/files/{stored.id}")
            assert r.status_code == 200 and r.content == b"ciao" and "attachment" in r.headers["content-disposition"]
            assert r.headers["x-content-type-options"] == "nosniff"
            user["v"] = "altro"
            assert (await c.get(f"/files/{stored.id}")).status_code == 404
            assert (await c.delete(f"/files/{stored.id}")).status_code == 404
            user["v"] = "giovanni"
            assert (await c.get("/files/..%2Fx")).status_code == 404
            assert (await c.delete(f"/files/{stored.id}")).status_code == 204
            assert (await c.get(f"/files/{stored.id}")).status_code == 404
    finally:
        app.dependency_overrides.clear()


# ------------------------------------------------------------------------------------ nell'agente

from tests.test_agent import of, run_agent, tc, wait_pending, world  # noqa: E402,F401
import asyncio  # noqa: E402


def call(name, arguments):
    return f"<tool_call>\n{json.dumps({'name': name, 'arguments': arguments})}\n</tool_call>"


async def test_agent_emits_file_event_and_model_gets_only_the_outcome(world, tmp_path):
    runtime = world.build(GENERATED_DIR=str(tmp_path / "gen"))
    outcome, em, llm, _ = await run_agent(world, [call("file_create", {"name": "nota.md", "content": "# Ciao\n\n- a"}), "Fatto."], runtime=runtime)
    assert outcome.status == "completed"
    (ev,) = of(em, "file")
    assert ev["file"]["name"] == "nota.md" and ev["file"]["kind"] == "file" and ev["action_id"] == of(em, "action_success")[0]["action_id"]
    names = [e["event"] for e in em.events]
    assert names.index("file") > names.index("action_success")
    assert "scheda scaricabile" in llm.calls[1][-1]["content"]


async def test_image_needs_consent_and_rejection_creates_nothing(world, tmp_path):
    runtime = world.build(GENERATED_DIR=str(tmp_path / "gen"), IMAGE_MODEL="img-1")
    task = asyncio.create_task(run_agent(world, [tc("image_generate", prompt="un gatto rosso"), "Ok."], runtime=runtime))
    pend = await wait_pending(runtime[0])
    assert "img-1" in pend["summary"]
    runtime[0].approvals.decide(pend["id"], False, "giovanni")
    _, em, _, _ = await task
    assert not of(em, "file") and of(em, "action_failed")
    assert not (tmp_path / "gen").exists() or not any((tmp_path / "gen").iterdir())


async def test_code_files_are_plain_text_without_fences(tmp_path):
    rt = make_runtime(tmp_path, GENERATED_DIR=str(tmp_path / "gen"))
    for name in ("app.py", "Main.java", "index.js", "util.ts", "x.cpp", "query.sql", "Dockerfile.dockerfile"):
        res = await rt.call("file_create", {"name": name, "content": "```python\nprint('ciao')\n```"}, actor="giovanni")
        assert not res.is_error, (name, res.code)
        stored = gf.store_for(rt.settings).get("giovanni", res.data["file"]["id"])
        assert stored.path.read_text() == "print('ciao')" and stored.name == name
    assert gf.strip_fence("testo\n```\na\n```\nancora") == "testo\n```\na\n```\nancora"   # blocchi in mezzo al testo restano
    rt.close()


@pytest.mark.parametrize("msg", [
    "genera immagine di un cane che corre", "creami l'immagine di un gatto", "fammi una foto di un tramonto", "genera un file con la lista della spesa",
    "creami un pdf con il riassunto", "scrivimi un file main.py con una funzione che somma", "crea una presentazione sul sistema solare",
    "generami uno zip con questi file", "crea un'immagine di un logo", "genera un file java con una classe Persona",
])
def test_router_sends_file_and_image_requests_to_agent(msg):
    from app.services.router import AGENT, RouteContext, decide
    d = decide(msg, RouteContext(terminal_blocked=True, filesystem_blocked=True), Settings(_env_file=None))
    assert d.route == AGENT and d.allowed_tools and "file_create" in d.allowed_tools, (msg, d.route, d.reasons, d.degraded_reason)


@pytest.mark.parametrize("msg", [
    "descrivi questa immagine", "spiegami cos'è un file system", "scrivi una funzione python che somma", "genera una descrizione dell'immagine",
])
def test_router_does_not_over_trigger(msg):
    from app.services.router import AGENT, RouteContext, decide
    assert decide(msg, RouteContext(), Settings(_env_file=None)).route != AGENT
