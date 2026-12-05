"""``doc-chipper extractor`` / ``python -m doc_chipper.extractor``.

    doc-chipper extractor --stdio                      frames on stdin/stdout
    doc-chipper extractor --socket /run/x.sock         frames on a Unix socket
        [--max-documents N] [--require-tmpfs] [--tmpdir DIR]
        [--settings-policy safe|all|none] [--default-converter NAME]

Logs go to stderr. In stdio mode stdout carries frames only: anything a
component prints is redirected to stderr.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import stat
import sys
from typing import BinaryIO, Optional

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2


def protect_stdio() -> tuple[BinaryIO, BinaryIO]:
    """Take fds 0/1 for frames and point the originals away from them.

    A stray ``print()`` or progress bar writing to fd 1, or code reading fd 0,
    would otherwise corrupt the frame stream. Must run before components are
    imported. Returns (reader, writer) over the original stdin/stdout.
    """
    frames_in = os.dup(0)
    frames_out = os.dup(1)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    os.dup2(2, 1)
    sys.stdin = open(os.devnull, encoding="utf-8")
    sys.stdout = sys.stderr
    return os.fdopen(frames_in, "rb"), os.fdopen(frames_out, "wb")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="doc-chipper extractor",
        description="Stateless extractor: one request at a time, nothing persisted.",
    )
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--stdio", action="store_true", help="frames on stdin/stdout (default)")
    transport.add_argument("--socket", metavar="PATH", help="listen on a Unix socket")
    parser.add_argument(
        "--max-documents",
        type=int,
        metavar="N",
        help="exit 0 after N extract requests so the caller starts a fresh process",
    )
    parser.add_argument(
        "--require-tmpfs",
        action="store_true",
        help="refuse to start unless the temp dir is tmpfs/ramfs (production)",
    )
    parser.add_argument(
        "--tmpdir", help="parent of per-request temp dirs (default: $DOC_CHIPPER_TMPDIR)"
    )
    parser.add_argument(
        "--settings-policy",
        choices=["safe", "all", "none"],
        default="safe",
        help="per-request component settings allowed (default: safe)",
    )
    parser.add_argument("--default-converter", help="converter applied when a request names none")
    parser.add_argument("--log-level", default="INFO")
    return parser


def _serve_socket(extractor, path: str) -> None:
    from doc_chipper.extractor.server import logger

    if os.path.lexists(path):
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            raise RuntimeError(f"'{path}' exists and is not a socket")
        os.unlink(path)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous_umask = os.umask(0o177)  # owner-only socket
    try:
        listener.bind(path)
    finally:
        os.umask(previous_umask)
    listener.listen(1)
    logger.info("Extractor listening on %s", path)
    try:
        while not extractor.stopped:
            conn, _ = listener.accept()
            with conn, conn.makefile("rb") as reader, conn.makefile("wb") as writer:
                extractor.serve(reader, writer)
            if not extractor.stopped:
                # One bad connection must not fail the listener.
                extractor.exit_code = 0
    finally:
        listener.close()
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    # Before anything else can write to stdout.
    stdio = None if args.socket else protect_stdio()
    logging.basicConfig(
        stream=sys.stderr,
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # SystemExit unwinds through the request's temp-dir cleanup.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))

    from doc_chipper.extractor.server import Extractor, ExtractorConfig

    try:
        config = ExtractorConfig(
            max_documents=args.max_documents,
            tmpdir=args.tmpdir,
            require_tmpfs=args.require_tmpfs,
            settings_policy=args.settings_policy,
            default_converter=args.default_converter,
        )
        extractor = Extractor(config)
    except (ValueError, RuntimeError) as e:
        print(f"doc-chipper extractor: {e}", file=sys.stderr)
        return EXIT_USAGE

    if stdio is not None:
        reader, writer = stdio
        with reader, writer:
            extractor.serve(reader, writer)
    else:
        try:
            _serve_socket(extractor, args.socket)
        except (OSError, RuntimeError) as e:
            print(f"doc-chipper extractor: {e}", file=sys.stderr)
            return EXIT_FAILURE
    return extractor.exit_code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
