"""``doc-chipper`` command line.

doc-chipper serve [--host H] [--port P] [--with-worker]   run the HTTP API
doc-chipper worker                                        run a job worker
doc-chipper extractor [--stdio | --socket PATH] ...       run a stateless extractor process
doc-chipper parse FILE [--parser NAME] [--enricher NAME]... [-o OUT]
                                                       parse locally, no service
doc-chipper components                                    list registered components
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
from typing import Optional

DEFAULT_PORT = 8000
EXIT_USAGE = 2
_SERVICE_EXTRA_HINT = (
    "doc-chipper {command} needs the job service dependencies, which are not installed "
    "({error}). Install them with: pip install 'doc-chipper[service]'"
)


def _service_missing(command: str, error: ImportError) -> int:
    print(_SERVICE_EXTRA_HINT.format(command=command, error=error), file=sys.stderr)
    return EXIT_USAGE


def _serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn

        from doc_chipper.service.app import create_app
    except ImportError as e:
        return _service_missing("serve", e)

    app = create_app(run_worker=args.with_worker)
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level=args.log_level.lower(),
        access_log=args.access_log,
    )
    return 0


def _worker(args: argparse.Namespace) -> int:
    try:
        from doc_chipper.service.config import get_settings
        from doc_chipper.service.store import build_store
        from doc_chipper.service.worker import Worker
    except ImportError as e:
        return _service_missing("worker", e)

    settings = get_settings()
    if settings.uses_memory_backend:
        print(
            "doc-chipper worker needs a shared store: set DOC_CHIPPER_REDIS_URL "
            "(or run `doc-chipper serve --with-worker` for a single process).",
            file=sys.stderr,
        )
        return EXIT_USAGE
    worker = Worker(build_store(settings), settings)
    signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    signal.signal(signal.SIGINT, lambda *_: worker.stop())
    worker.run_forever()
    return 0


def _extractor(args: argparse.Namespace, extra: list[str]) -> int:
    from doc_chipper.extractor.__main__ import main as extractor_main

    return extractor_main(["--log-level", args.log_level, *extra])


def _parse(args: argparse.Namespace) -> int:
    from doc_chipper.core.document import DocumentInput
    from doc_chipper.pipeline import PipelineOptions, run_pipeline

    settings = json.loads(args.settings) if args.settings else {}
    result = run_pipeline(
        DocumentInput.from_path(args.file, mime_type=args.mime_type or ""),
        PipelineOptions(
            parser=args.parser,
            converter=args.converter,
            enrichers=args.enricher or [],
            settings=settings,
        ),
    )
    payload = json.dumps(result.export, indent=2 if args.pretty else None)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(payload)
    else:
        sys.stdout.write(payload + "\n")
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def _components(args: argparse.Namespace) -> int:
    from doc_chipper.core.exceptions import ComponentNotFoundError
    from doc_chipper.registry import ComponentKind, list_components

    for kind in ComponentKind:
        print(f"{kind.value}:")
        for name, info in sorted(list_components(kind).items()):
            try:
                cls = info.load()
                print(f"  {name:<14} {cls.title or cls.__name__}")
            except ComponentNotFoundError as e:
                print(f"  {name:<14} (unavailable: {e})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="doc-chipper", description=__doc__.split("\n\n")[0])
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument(
        "--with-worker", action="store_true", help="also process jobs in this process"
    )
    serve.add_argument(
        "--access-log",
        action="store_true",
        help="enable the HTTP access log (off by default: it would record ?access_key=)",
    )
    serve.set_defaults(func=_serve)

    worker = sub.add_parser("worker", help="run a job worker")
    worker.set_defaults(func=_worker)

    parse = sub.add_parser("parse", help="parse a file locally and print the export JSON")
    parse.add_argument("file")
    parse.add_argument("--parser", help="parser name (default: route by file type)")
    parse.add_argument("--converter", help="converter to apply first (e.g. gotenberg)")
    parse.add_argument("--enricher", action="append", help="enricher to run (repeatable)")
    parse.add_argument("--mime-type", help="override the MIME type guessed from the name")
    parse.add_argument("--settings", help='JSON: {"component": {"setting": value}}')
    parse.add_argument("-o", "--output", help="write JSON here instead of stdout")
    parse.add_argument("--pretty", action="store_true")
    parse.set_defaults(func=_parse)

    # Options are parsed by doc_chipper.extractor.__main__ (see `doc-chipper extractor --help`).
    sub.add_parser(
        "extractor",
        help="run a stateless extractor process (stdio or Unix socket)",
        add_help=False,
    )

    components = sub.add_parser("components", help="list registered components")
    components.set_defaults(func=_components)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if args.command == "extractor":
        # Its own entry point: it must claim stdout before anything logs.
        return _extractor(args, extra)
    if extra:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    logging.basicConfig(
        level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
