"""The stateless extractor: one warm process, one request at a time, nothing kept.

An embedder (e.g. a sandboxed DMS unit) starts ``doc-chipper extractor`` and
drives it over stdio or a Unix socket with the framing in
:mod:`doc_chipper.extractor.protocol`.

Requests::

    hello     -> {"ok", "version", "protocol", "pid", "components"}
    extract   header: mime_type, filename?, title?, document_id?, options
              parts:  input
              -> header: ok, parser, converted_by, enrichers_applied,
                         diagnostics, provenance, warnings, timings
                 parts:  export (JSON), thumbnail?, converted_pdf?,
                         image:<content_hash>* (tokens reference
                         "doc-chipper-image:<content_hash>"),
                         child:<n>* with options.expander (header adds
                         expanded_by, record, children metadata)
    stamp       header: mime_type, filename?, document_id?, token, stamper?, options?
                parts:  input
                -> header: ok, stamper; parts: output (the stamped file)
    read_stamp  header: mime_type, filename?, stamper?
                parts:  input
                -> header: ok, stamper, token (null when unstamped)
    shutdown  -> {"ok": true}; the process then exits 0

Failures come back as ``{"ok": false, "error": {"type", "message",
"transient", "code"}, "diagnostics": [...]}`` and the process keeps serving.

What "stateless" means here:

- Each request runs inside a fresh temporary directory (under
  ``DOC_CHIPPER_TMPDIR``) that is set as the process temp dir and removed before
  the response is sent. With ``require_tmpfs`` the process refuses to start
  unless that directory is on ``tmpfs``/``ramfs``.
- No image store is registered and nothing is written anywhere else.
- Warm state is limited to loaded code and models (e.g. spaCy pipelines).
- Deadlines and resource limits belong to the caller (kill the process,
  cgroups); after ``max_documents`` requests the process exits so the caller
  can start a fresh one.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, BinaryIO, Optional

import doc_chipper
from doc_chipper.core.document import DocumentInput
from doc_chipper.extraction import Extraction, classify_error
from doc_chipper.extractor.protocol import (
    CHILD_PART_PREFIX,
    IMAGE_PART_PREFIX,
    PROTOCOL_VERSION,
    Frame,
    Part,
    ProtocolError,
)
from doc_chipper.extractor.protocol import read_frame as _read_frame
from doc_chipper.extractor.protocol import write_frame as _write_frame
from doc_chipper.options import IMAGES_SEPARATE, PipelineOptions
from doc_chipper.pipeline import run_pipeline
from doc_chipper.policy import POLICIES, check_settings, component_kinds, is_network_setting
from doc_chipper.registry import component_catalog
from doc_chipper.stamping import get_stamper

logger = logging.getLogger(__name__)

TMPDIR_ENV = "DOC_CHIPPER_TMPDIR"
REQUEST_DIR_PREFIX = "doc-chipper-req-"
LOCK_FILE = ".doc-chipper-lock"
_UNLOCKED_GRACE_SECONDS = 60
MEMORY_FILESYSTEMS = frozenset({"tmpfs", "ramfs"})
_TEMP_ENV_VARS = ("TMPDIR", "TEMP", "TMP")
_MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}
# The extractor's own output defaults (the service keeps today's shape):
# images out of line, compact PAWLs, per-token character offsets.
EXTRACTOR_OPTION_DEFAULTS = {
    "images": IMAGES_SEPARATE,
    "compact_pawls": True,
    "token_offsets": True,
}


class InvalidRequest(ValueError):
    """A well-framed request that is missing or misusing fields."""


class TempCleanupError(RuntimeError):
    """A request's temp directory could not be removed; the process must exit."""


@dataclass
class ExtractorConfig:
    """How an extractor process behaves.

    Attributes:
        max_documents: Exit after this many ``extract`` requests (None: never).
        tmpdir: Parent of the per-request temp directories (default:
            ``$DOC_CHIPPER_TMPDIR``, else the system temp dir).
        require_tmpfs: Refuse to start unless ``tmpdir`` is memory-backed.
        settings_policy: Per-request settings policy (``safe``/``all``/``none``).
        default_converter: Converter applied when a request names none.
    """

    max_documents: Optional[int] = None
    tmpdir: Optional[str] = None
    require_tmpfs: bool = False
    settings_policy: str = "safe"
    default_converter: Optional[str] = None

    def __post_init__(self) -> None:
        if self.settings_policy not in POLICIES:
            raise ValueError(f"settings_policy must be one of: {', '.join(POLICIES)}")
        if self.max_documents is not None and self.max_documents < 1:
            raise ValueError("max_documents must be at least 1")


# --------------------------------------------------------------------------- #
# Temp directories
# --------------------------------------------------------------------------- #
def _unescape_mount_field(value: str) -> str:
    """Decode the octal escapes (``\\040`` for space) used in /proc/mounts."""
    out, i = [], 0
    while i < len(value):
        if value[i] == "\\" and i + 4 <= len(value) and value[i + 1 : i + 4].isdigit():
            out.append(chr(int(value[i + 1 : i + 4], 8)))
            i += 4
        else:
            out.append(value[i])
            i += 1
    return "".join(out)


def filesystem_type(path: str, mounts_path: str = "/proc/mounts") -> Optional[str]:
    """Filesystem type of the mount holding ``path``, or None if unknown."""
    target = os.path.realpath(path)
    try:
        with open(mounts_path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return None
    best: Optional[tuple[int, str]] = None
    for line in lines:
        fields = line.split()
        if len(fields) < 3:
            continue
        mount_point = _unescape_mount_field(fields[1])
        prefix = mount_point.rstrip("/") + "/"
        if target == mount_point or target.startswith(prefix):
            # Later entries shadow earlier ones on the same mount point.
            if best is None or len(mount_point) >= best[0]:
                best = (len(mount_point), fields[2])
    return best[1] if best else None


def resolve_tmpdir(
    config: ExtractorConfig, mounts_path: str = "/proc/mounts"
) -> tuple[str, Optional[str]]:
    """The base temp dir and its filesystem type, enforcing ``require_tmpfs``.

    Raises:
        RuntimeError: When ``require_tmpfs`` is set and the directory is not
            (or cannot be shown to be) memory-backed.
    """
    base = config.tmpdir or os.environ.get(TMPDIR_ENV) or tempfile.gettempdir()
    base = os.path.realpath(base)
    if not os.path.isdir(base):
        raise RuntimeError(f"Temp dir '{base}' does not exist")
    fstype = filesystem_type(base, mounts_path)
    if fstype not in MEMORY_FILESYSTEMS:
        message = (
            f"Temp dir '{base}' is on {fstype or 'an unknown filesystem'}, not tmpfs/ramfs: "
            "per-request temp files could reach persistent storage"
        )
        if config.require_tmpfs:
            raise RuntimeError(message)
        logger.warning("%s (pass --require-tmpfs in production)", message)
    return base, fstype


@contextmanager
def request_tempdir(base: str) -> Iterator[str]:
    """A fresh temp dir, set as the process temp dir, removed on exit.

    Requests are sequential, so rebinding the process-wide ``tempfile.tempdir``
    (and ``TMPDIR`` for child processes) is safe. The dir holds an exclusive
    ``flock`` on its lock file for its lifetime, which tells a sibling
    extractor's :func:`sweep_orphaned_request_dirs` that it is in use.
    """
    path = tempfile.mkdtemp(prefix=REQUEST_DIR_PREFIX, dir=base)
    lock_fd = os.open(os.path.join(path, LOCK_FILE), os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX)
    saved_tempdir = tempfile.tempdir
    saved_env = {name: os.environ.get(name) for name in _TEMP_ENV_VARS}
    tempfile.tempdir = path
    for name in _TEMP_ENV_VARS:
        os.environ[name] = path
    try:
        yield path
    finally:
        tempfile.tempdir = saved_tempdir
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        try:
            _remove_tree(path)
        finally:
            os.close(lock_fd)


def _in_use(path: str) -> bool:
    """Whether a live process holds the request dir's lock."""
    lock_path = os.path.join(path, LOCK_FILE)
    try:
        fd = os.open(lock_path, os.O_RDONLY)
    except FileNotFoundError:
        # No lock yet: either just created (lock follows immediately) or
        # left by a crash; only the latter is old.
        try:
            age = time.time() - os.stat(path).st_mtime
        except FileNotFoundError:
            return True  # already gone
        return age < _UNLOCKED_GRACE_SECONDS
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)  # closing releases a lock we took
    return False


def sweep_orphaned_request_dirs(base: str) -> list[str]:
    """Remove request dirs whose extractor process no longer exists.

    A process killed with SIGKILL (a caller's deadline, the OOM killer) never
    runs its cleanup, so its request dir, possibly holding plaintext copies of
    the document, would otherwise outlive it on a shared tmpfs. Ownership is
    decided by ``flock``, not by PID, so it holds across containers and PID
    namespaces (every containerised extractor is PID 1). Dirs of live
    processes, such as pool siblings sharing ``base``, are left alone.
    """
    removed = []
    for name in os.listdir(base):
        path = os.path.join(base, name)
        if not name.startswith(REQUEST_DIR_PREFIX) or os.path.islink(path):
            continue
        if not os.path.isdir(path) or _in_use(path):
            continue
        shutil.rmtree(path, ignore_errors=True)
        removed.append(path)
    if removed:
        logger.warning("Removed %d orphaned request temp dir(s)", len(removed))
    return removed


def _remove_tree(path: str) -> None:
    try:
        shutil.rmtree(path)
    except OSError as e:
        raise TempCleanupError(f"Could not remove request temp dir '{path}': {e}") from e


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #
def error_header(request_id: Any, exc: BaseException) -> dict[str, Any]:
    transient, code = classify_error(exc)
    diagnostics = getattr(exc, "diagnostics", None) or []
    return {
        "id": request_id,
        "ok": False,
        "error": {
            "type": type(exc).__name__,
            "message": str(exc),
            "transient": transient,
            "code": code,
        },
        "diagnostics": [d.to_dict() for d in diagnostics],
    }


class Extractor:
    """Request handling shared by the stdio and Unix-socket transports."""

    def __init__(self, config: Optional[ExtractorConfig] = None, *, tmpdir: Optional[str] = None):
        self.config = config or ExtractorConfig()
        if tmpdir is None:
            tmpdir, _ = resolve_tmpdir(self.config)
        self.tmpdir = tmpdir
        sweep_orphaned_request_dirs(tmpdir)
        self.documents_handled = 0
        self.stopped = False
        # Non-zero when the process must exit because of a failure.
        self.exit_code = 0

    # --- loop -------------------------------------------------------------------
    def serve(self, reader: BinaryIO, writer: BinaryIO) -> None:
        """Serve one connection until EOF, ``shutdown`` or a stop condition."""
        while not self.stopped:
            try:
                frame = _read_frame(reader)
            except ProtocolError as e:
                # The stream is misaligned; answer once and drop the connection.
                logger.warning("Protocol error; closing connection: %s", e)
                self._send(writer, error_header(None, e))
                # Distinguish a desynchronised stream from a normal recycle.
                self.exit_code = 1
                return
            if frame is None:
                return
            header, parts = self.handle(frame)
            if not self._send(writer, header, parts):
                return

    def _send(
        self, writer: BinaryIO, header: dict[str, Any], parts: Optional[list[Part]] = None
    ) -> bool:
        try:
            _write_frame(writer, header, parts)
            return True
        except (BrokenPipeError, ConnectionResetError, ValueError):
            # ValueError: the stream was closed underneath us.
            logger.warning("Caller went away before the response was written")
            return False

    def handle(self, frame: Frame) -> tuple[dict[str, Any], list[Part]]:
        """Answer one request. Never raises for request-level failures."""
        request_id = frame.header.get("id")
        op = frame.header.get("op")
        try:
            if op == "hello":
                return self._hello(request_id), []
            if op == "shutdown":
                self.stopped = True
                return {"id": request_id, "ok": True}, []
            if op == "extract":
                return self._extract(request_id, frame)
            if op in ("stamp", "read_stamp"):
                return self._stamp(request_id, op, frame)
            raise InvalidRequest(
                f"Unknown op {op!r}; expected hello, extract, stamp, read_stamp or shutdown"
            )
        except TempCleanupError as e:
            logger.error("%s; exiting", e)
            self.stopped = True
            self.exit_code = 1
            return error_header(request_id, e), []
        except Exception as e:
            transient, code = classify_error(e)
            logger.warning(
                "Request %s (%s) failed: %s transient=%s code=%s",
                request_id,
                op,
                type(e).__name__,
                transient,
                code,
                # Tracebacks of unexpected errors help; component errors say enough.
                exc_info=not isinstance(e, (doc_chipper.DocChipperError, ValueError, LookupError)),
            )
            return error_header(request_id, e), []

    def _hello(self, request_id: Any) -> dict[str, Any]:
        return {
            "id": request_id,
            "ok": True,
            "version": doc_chipper.__version__,
            "protocol": PROTOCOL_VERSION,
            "pid": os.getpid(),
            "components": component_catalog(),
        }

    def _count_document(self) -> None:
        self.documents_handled += 1
        if self.config.max_documents and self.documents_handled >= self.config.max_documents:
            # Finish this response, then exit so the caller recycles the process.
            self.stopped = True

    def _extract(self, request_id: Any, frame: Frame) -> tuple[dict[str, Any], list[Part]]:
        self._count_document()
        header = frame.header
        document = self._document(header, frame)
        options = self._options(header)
        started = time.monotonic()
        with request_tempdir(self.tmpdir):
            result = run_pipeline(document, options)
        logger.info(
            "Request %s: %d bytes, parser=%s, %.2fs",
            request_id,
            len(document.data),
            result.parser,
            time.monotonic() - started,
        )
        return self._success(request_id, result)

    def _stamp(self, request_id: Any, op: str, frame: Frame) -> tuple[dict[str, Any], list[Part]]:
        self._count_document()
        header = frame.header
        document = self._document(header, frame)
        name = header.get("stamper")
        if name is not None and not isinstance(name, str):
            raise InvalidRequest("'stamper' must be a string")
        name, stamper = get_stamper(document, name, allow_class_paths=False)
        if op == "read_stamp":
            with request_tempdir(self.tmpdir):
                token = stamper.read(document)
            return {"id": request_id, "ok": True, "stamper": name, "token": token}, []
        token = header.get("token")
        if not isinstance(token, str):
            raise InvalidRequest("stamp needs a 'token' string")
        options = header.get("options") or {}
        if not isinstance(options, dict):
            raise InvalidRequest("'options' must be an object")
        schema = stamper.get_settings_schema()
        for key in options:
            info = schema.get(key)
            if info is None or info.get("type") == "secret" or is_network_setting(key):
                raise InvalidRequest(f"Stamper '{name}' takes no option '{key}'")
        with request_tempdir(self.tmpdir):
            stamped = stamper.stamp(document, token, **options)
        logger.info("Request %s: stamped %d bytes with %s", request_id, len(document.data), name)
        return (
            {"id": request_id, "ok": True, "stamper": name},
            [Part("output", stamped.data, stamped.mime_type)],
        )

    def _document(self, header: dict[str, Any], frame: Frame) -> DocumentInput:
        part = frame.part("input")
        if part is None:
            raise InvalidRequest(f"{frame.header.get('op')} needs an 'input' part")
        for name in ("mime_type", "filename", "title", "document_id"):
            if header.get(name) is not None and not isinstance(header[name], str):
                raise InvalidRequest(f"'{name}' must be a string")
        return DocumentInput(
            data=part.data,
            filename=header.get("filename") or "document",
            mime_type=header.get("mime_type") or "",
            title=header.get("title") or "",
            document_id=header.get("document_id") or "",
        )

    def _options(self, header: dict[str, Any]) -> PipelineOptions:
        raw = header.get("options")
        if raw is not None and not isinstance(raw, dict):
            raise InvalidRequest("'options' must be an object")
        options = PipelineOptions.from_dict(
            raw,
            default_converter=self.config.default_converter,
            allow_class_paths=False,
            request_defaults=EXTRACTOR_OPTION_DEFAULTS,
        )
        # Resolving every named component (the default converter included)
        # fails a bad request before any work.
        kinds = component_kinds(options)
        check_settings(options.settings, self.config.settings_policy, kinds)
        return options

    def _success(self, request_id: Any, result: Extraction) -> tuple[dict[str, Any], list[Part]]:
        parts = [
            Part(
                "export",
                json.dumps(result.export, separators=(",", ":")).encode("utf-8"),
                "application/json",
            )
        ]
        if result.thumbnail is not None:
            data, extension = result.thumbnail
            media_type = _MEDIA_TYPES.get(extension.lower(), "application/octet-stream")
            parts.append(Part("thumbnail", data, media_type))
        if result.converted_pdf is not None:
            parts.append(Part("converted_pdf", result.converted_pdf, "application/pdf"))
        for content_hash, image in result.images.items():
            media_type = _MEDIA_TYPES.get(image.format.lower(), "application/octet-stream")
            parts.append(Part(f"{IMAGE_PART_PREFIX}{content_hash}", image.data, media_type))
        children = []
        for index, child in enumerate(result.children):
            children.append(
                {
                    "index": index,
                    "filename": child.filename,
                    "mime_type": child.mime_type,
                    "title": child.title,
                    "metadata": child.metadata,
                }
            )
            parts.append(Part(f"{CHILD_PART_PREFIX}{index}", child.data, child.mime_type))
        header = {
            "id": request_id,
            "ok": True,
            "parser": result.parser,
            "converted_by": result.converted_by,
            "enrichers_applied": result.enrichers_applied,
            "diagnostics": [d.to_dict() for d in result.diagnostics],
            "provenance": result.provenance.to_dict() if result.provenance else None,
            "warnings": result.warnings,
            "timings": result.timings,
        }
        if result.expanded_by is not None:
            header["expanded_by"] = result.expanded_by
            header["record"] = result.record
            header["children"] = children
        return header, parts
