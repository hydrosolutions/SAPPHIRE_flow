from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPT = Path(__file__).resolve().parents[3] / "tools" / "prepare_docs_pages.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("prepare_docs_pages", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _page(body: str) -> str:
    head = "<head><meta charset='utf-8'></head>"
    return f"<!doctype html><html>{head}<body>{body}</body></html>"


def _prepare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pages: dict[str, str]
) -> None:
    module = _load()
    monkeypatch.setattr(module, "PUBLIC_FILES", tuple(pages))
    source = tmp_path / "site"
    source.mkdir()
    for name, body in pages.items():
        (source / name).write_text(_page(body), encoding="utf-8")
    module.prepare_site(source, tmp_path / "out")


GOOD = {
    "index.html": "<a href='guide.html#top'>guide</a><br>",
    "guide.html": "<h1 id='top'>Guide</h1><a href='index.html'>home</a>",
}


class TestPrepareSite:
    def test_accepts_linked_well_formed_pages(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _prepare(tmp_path, monkeypatch, GOOD)
        assert (tmp_path / "out" / "guide.html").is_file()

    def test_rejects_missing_anchor(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pages = {**GOOD, "index.html": "<a href='guide.html#absent'>guide</a>"}
        with pytest.raises(ValueError, match="no matching anchor"):
            _prepare(tmp_path, monkeypatch, pages)

    def test_rejects_duplicate_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pages = {
            **GOOD,
            "guide.html": (
                "<h1 id='top'>A</h1><h2 id='top'>B</h2><a href='index.html'>h</a>"
            ),
        }
        with pytest.raises(ValueError, match="duplicate id"):
            _prepare(tmp_path, monkeypatch, pages)

    def test_rejects_orphan_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pages = {
            **GOOD,
            "index.html": "<p>no links</p>",
            "lonely.html": "<a href='index.html'>h</a>",
        }
        with pytest.raises(ValueError, match="not reachable"):
            _prepare(tmp_path, monkeypatch, pages)

    def test_rejects_unclosed_tag(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pages = {
            **GOOD,
            "guide.html": "<div><h1 id='top'>G</h1><a href='index.html'>h</a>",
        }
        with pytest.raises(ValueError, match="unclosed|unexpected"):
            _prepare(tmp_path, monkeypatch, pages)

    def test_rejects_mismatched_closing_tag(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pages = {
            **GOOD,
            "guide.html": (
                "<p><b>x</p></b><h1 id='top'>G</h1><a href='index.html'>h</a>"
            ),
        }
        with pytest.raises(ValueError, match="unexpected"):
            _prepare(tmp_path, monkeypatch, pages)

    def test_rejects_pages_that_only_link_to_each_other(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pages = {
            "index.html": "<p>no links</p>",
            "a.html": "<a href='b.html'>b</a>",
            "b.html": "<a href='a.html'>a</a>",
        }
        with pytest.raises(ValueError, match="not reachable"):
            _prepare(tmp_path, monkeypatch, pages)
