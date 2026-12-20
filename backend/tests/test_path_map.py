"""Mappa percorsi container ⇄ PC: si mostra lo stile Windows e si accetta quando l'utente lo scrive."""
from app.services.path_map import parse, to_container, to_display

MAP = r"/workspace=C:\Users\te\Progetti;/mnt/d=D:\;/workspace/pesante=E:\Altro"


def test_parse_ignores_garbage():
    assert parse("") == [] and parse("senza uguale;=;x=") == []
    assert parse(MAP)[0] == ("/workspace", r"C:\Users\te\Progetti")


def test_display_uses_windows_style_and_longest_prefix():
    assert to_display("/workspace/app/src/main.py", MAP) == r"C:\Users\te\Progetti\app\src\main.py"
    assert to_display("/workspace", MAP) == r"C:\Users\te\Progetti"
    assert to_display("/mnt/d", MAP) == "D:\\" and to_display("/mnt/d/foto/a.md", MAP) == r"D:\foto\a.md"
    assert to_display("/workspace/pesante/x", MAP) == r"E:\Altro\x"
    assert to_display("/workspace2/x", MAP) == "/workspace2/x"     # prefisso solo testuale: nessuna conversione
    assert to_display("/altro/x", MAP) == "/altro/x" and to_display("", MAP) == "" and to_display("/workspace/a", "") == "/workspace/a"


def test_container_accepts_either_slash_any_case_and_quotes():
    assert to_container(r"C:\Users\te\Progetti\app\src", MAP) == "/workspace/app/src"
    assert to_container("c:/users/TE/progetti/app", MAP) == "/workspace/app"
    assert to_container('"C:\\Users\\te\\Progetti"', MAP) == "/workspace"
    assert to_container(r"D:\foto", MAP) == "/mnt/d/foto" and to_container("D:\\", MAP) == "/mnt/d"
    assert to_container(r"C:\Users\te\ProgettiAltri\x", MAP) == r"C:\Users\te\ProgettiAltri\x"   # non è dentro la radice
    assert to_container("/workspace/app", MAP) == "/workspace/app" and to_container("abc123-id", MAP) == "abc123-id"


def test_roundtrip():
    for p in ("/workspace/a/b.md", "/mnt/d/x/y", "/workspace"):
        assert to_container(to_display(p, MAP), MAP) == p
