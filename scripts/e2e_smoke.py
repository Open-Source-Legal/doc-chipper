"""End-to-end smoke test against a running Doc Chipper stack.

    docker compose --profile parsers --profile warp-ingest up -d
    python scripts/e2e_smoke.py --url http://localhost:8000 --api-key "$DOC_CHIPPER_API_KEYS"

Exercises, over real HTTP:
  * TXT via the default text parser, collected by POLLING
  * PDF via Warp-Ingest, collected by SSE SUBSCRIPTION
  * DOCX via Docxodus
  * HTML converted to PDF by Gotenberg, then parsed
  * a wrong access key and an unknown job both returning the same 404
  * submission without the API key returning 401
"""

from __future__ import annotations

import argparse
import io
import sys
import time
import zipfile
from pathlib import Path

import httpx

from doc_chipper.client import DocChipperClient

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


def minimal_docx(paragraphs: list[str]) -> bytes:
    """A valid single-part DOCX built with the stdlib."""
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        ),
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>"
        ),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, xml in parts.items():
            zf.writestr(name, xml)
    return buf.getvalue()


def check(label: str, condition: bool, detail: str = "") -> None:
    print(f"  [{'ok' if condition else 'FAIL'}] {label}{(' — ' + detail) if detail else ''}")
    if not condition:
        raise SystemExit(1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--timeout", type=float, default=300)
    args = ap.parse_args()

    client = DocChipperClient(args.url, api_key=args.api_key or None, timeout=args.timeout)

    print("1. TXT, default parser, polling")
    job = client.submit(FIXTURES / "sample_contract.txt", thumbnail=True)
    check("submit returned job id + access key", bool(job.job_id and job.access_key))
    started = time.monotonic()
    export = client.wait(job, timeout=args.timeout)
    status = client.status(job)
    check(
        "parsed",
        len(export["labelled_text"]) > 0,
        f"{len(export['labelled_text'])} sentence annotations, parser={status['parser']}, "
        f"{time.monotonic() - started:.1f}s",
    )
    check("thumbnail", client.thumbnail(job)[:8] == b"\x89PNG\r\n\x1a\n")

    print("2. PDF via warp_ingest, SSE subscription")
    job = client.submit(FIXTURES / "sample_contract.pdf", parser="warp_ingest")
    events = list(client.events(job))
    stages = [e["data"].get("stage") for e in events if e["type"] == "progress"]
    statuses = [e["status"] for e in events if e["type"] == "status"]
    check("event stream ended on success", statuses[-1] == "succeeded", f"statuses={statuses}")
    check("progress events", "parsing" in stages, f"stages={stages}")
    export = client.result(job)
    tokens = sum(len(p["tokens"]) for p in export["pawls_file_content"])
    check(
        "PDF export",
        export["page_count"] > 0 and tokens > 0,
        f"{export['page_count']} pages, {tokens} tokens, {len(export['labelled_text'])} annotations",
    )

    print("3. DOCX via docxodus")
    docx = minimal_docx(["Section 1. Definitions.", "Section 2. Payment terms apply."])
    job = client.submit(docx, filename="agreement.docx")
    export = client.wait(job, timeout=args.timeout)
    check("DOCX export", "Payment terms" in export["content"], repr(export["content"][:60]))

    print("4. HTML -> PDF via gotenberg, then warp_ingest")
    html = b"<html><body><h1>Master Services Agreement</h1><p>The parties agree.</p></body></html>"
    job = client.submit(html, filename="msa.html", converter="gotenberg", parser="warp_ingest")
    export = client.wait(job, timeout=args.timeout)
    status = client.status(job)
    check(
        "converted + parsed",
        status["converted_by"] == "gotenberg" and "Agreement" in export["content"],
        repr(export["content"][:60]),
    )

    print("5. Access control")
    raw = httpx.Client(base_url=args.url)
    wrong = raw.get(f"/v1/jobs/{job.job_id}", headers={"X-Access-Key": "wrong"})
    unknown = raw.get("/v1/jobs/" + "0" * 32, headers={"X-Access-Key": job.access_key})
    check("wrong key → 404", wrong.status_code == 404)
    check(
        "unknown job → identical 404", unknown.status_code == 404 and wrong.json() == unknown.json()
    )
    other = client.submit(b"other doc", filename="x.txt")
    cross = raw.get(f"/v1/jobs/{other.job_id}", headers={"X-Access-Key": job.access_key})
    check("another job's key → 404", cross.status_code == 404)
    if args.api_key:
        unauth = raw.post("/v1/jobs", files={"file": ("a.txt", b"x", "text/plain")})
        check("submit without API key → 401", unauth.status_code == 401)

    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
