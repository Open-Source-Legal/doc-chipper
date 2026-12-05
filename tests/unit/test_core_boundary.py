"""Core must not depend on the job service or service-only packages.

Doc Chipper ships one distribution with two front ends: ``doc_chipper.service`` (the
stateful job service) and ``doc_chipper.extractor`` (the stateless worker). The
``extractor`` Docker image installs no service dependencies, so importing core
or any registered component must never pull them in. The check runs in a
fresh interpreter whose import system refuses the blocked modules.
"""

import json
import subprocess
import sys
import textwrap

import pytest

BLOCKED = [
    "doc_chipper.service",
    "doc_chipper.client",
    "fastapi",
    "starlette",
    "uvicorn",
    "redis",
    "pydantic_settings",
    "multipart",
    "python_multipart",
    "extract_msg",
    "pypff",
]

CORE_MODULES = [
    "doc_chipper",
    "doc_chipper.cli",
    "doc_chipper.pipeline",
    "doc_chipper.extraction",
    "doc_chipper.options",
    "doc_chipper.policy",
    "doc_chipper.registry",
    "doc_chipper.extractor",
    "doc_chipper.extractor.server",
    "doc_chipper.extractor.client",
    "doc_chipper.extractor.__main__",
]

_PROBE = textwrap.dedent(
    """
    import importlib, json, sys

    BLOCKED = {blocked!r}

    class Blocker:
        def find_spec(self, name, path=None, target=None):
            if any(name == b or name.startswith(b + ".") for b in BLOCKED):
                raise ImportError(f"core imported blocked module {{name!r}}")
            return None

    sys.meta_path.insert(0, Blocker())

    for module in {modules!r}:
        importlib.import_module(module)

    from doc_chipper.core.exceptions import ComponentNotFoundError
    from doc_chipper.registry import ComponentKind, list_components

    loaded, skipped = [], []
    for kind in ComponentKind:
        for name, info in sorted(list_components(kind).items()):
            try:
                info.load()
            except ComponentNotFoundError as e:
                # A missing optional extra (e.g. llamaparse) is fine; a
                # blocked service module is not.
                if "blocked module" in str(e):
                    raise
                skipped.append(f"{{kind.value}}:{{name}}")
            else:
                loaded.append(f"{{kind.value}}:{{name}}")
    print(json.dumps({{"loaded": loaded, "skipped": skipped}}))
    """
)


def _probe(modules: list[str]) -> subprocess.CompletedProcess:
    code = _PROBE.format(blocked=BLOCKED, modules=modules)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)


def test_core_and_components_import_without_service_dependencies():
    result = _probe(CORE_MODULES)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    # Sanity: the probe really loaded the in-process built-ins.
    assert "parsers:text" in report["loaded"]
    assert "parsers:markdown" in report["loaded"]
    assert {"expanders:msg", "expanders:pst"} <= set(report["loaded"])


@pytest.mark.parametrize("module", ["doc_chipper.service.app", "fastapi"])
def test_probe_detects_a_blocked_import(module):
    """Guard the guard: importing a blocked module must fail the probe."""
    result = _probe([module])
    assert result.returncode != 0
    assert "blocked module" in result.stderr
