import json
import sys

import pytest

from doc_chipper.cli import build_parser, main
from tests.helpers import SAMPLE_TXT_FILE_ONE_PATH

PARAGRAPHS = json.dumps({"text": {"chunkers": [{"name": "paragraph"}]}})


def test_parse_to_stdout(capsys):
    assert main(["parse", str(SAMPLE_TXT_FILE_ONE_PATH), "--settings", PARAGRAPHS]) == 0
    export = json.loads(capsys.readouterr().out)
    assert export["content"] == SAMPLE_TXT_FILE_ONE_PATH.read_text()
    assert export["labelled_text"]


def test_parse_to_file(tmp_path):
    out = tmp_path / "out.json"
    md = tmp_path / "doc.md"
    md.write_text("# Title\n\nBody")
    assert main(["parse", str(md), "-o", str(out), "--pretty"]) == 0
    assert json.loads(out.read_text())["content"] == "# Title\n\nBody"


def test_components_lists_builtins(capsys):
    assert main(["components"]) == 0
    out = capsys.readouterr().out
    for name in ("docling", "gotenberg", "pdf_outline", "text"):
        assert name in out


def test_worker_refuses_memory_backend(capsys, monkeypatch):
    from doc_chipper.service import config

    config.get_settings.cache_clear()
    monkeypatch.setenv("DOC_CHIPPER_REDIS_URL", "memory://")
    try:
        assert main(["worker"]) == 2
    finally:
        config.get_settings.cache_clear()
    assert "DOC_CHIPPER_REDIS_URL" in capsys.readouterr().err


def test_command_required():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])


def test_serve_without_service_extra_explains(capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    assert main(["serve"]) == 2
    err = capsys.readouterr().err
    assert "doc-chipper[service]" in err and "serve" in err


def test_worker_without_service_extra_explains(capsys, monkeypatch):
    for name in [m for m in sys.modules if m.startswith("doc_chipper.service")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "pydantic_settings", None)
    assert main(["worker"]) == 2
    assert "doc-chipper[service]" in capsys.readouterr().err
