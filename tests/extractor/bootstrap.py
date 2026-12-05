"""Run the extractor entry point with the test stubs registered (for subprocess tests)."""

import sys

from tests.extractor.stubs import register_stubs

if __name__ == "__main__":
    register_stubs()
    from doc_chipper.extractor.__main__ import main

    sys.exit(main(sys.argv[1:]))
