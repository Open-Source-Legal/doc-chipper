"""
Base class for parsers that support chunked processing of large documents.

When a document exceeds a configurable page threshold, BaseChunkedParser
automatically splits the PDF into smaller page-range chunks, parses each
chunk independently (optionally in parallel), and reassembles the results
into a single ``OpenContractDocExport``.

Subclasses implement ``_parse_single_chunk_impl()`` instead of
``_parse_document_impl()``.  The public API (``parse_document``) is
unchanged. Chunks run in a thread pool inside the calling process.
"""

import io
import logging
import time
from abc import abstractmethod
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import ClassVar, Optional, cast

from pypdf import PdfReader

from doc_chipper.constants import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_RETRY_LIMIT,
    DEFAULT_MAX_CONCURRENT_CHUNKS,
    DEFAULT_MAX_PAGES_PER_CHUNK,
    DEFAULT_MIN_PAGES_FOR_CHUNKING,
    MAX_CHUNK_RETRY_BACKOFF_SECONDS,
)
from doc_chipper.core.chunk_reassembler import ChunkReassembler
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.parser import BaseParser
from doc_chipper.types.dicts import OpenContractDocExport
from doc_chipper.utils.pdf_splitting import (
    PageChunk,
    calculate_page_chunks_with_overlap,
    get_pdf_page_count,
    split_pdf_by_page_range,
)

logger = logging.getLogger(__name__)


class BaseChunkedParser(BaseParser):
    """
    Extension of :class:`BaseParser` that transparently chunks large PDFs.

    Subclasses must implement :meth:`_parse_single_chunk_impl` which receives
    the raw PDF bytes for a single chunk.  The base class handles:

    * Deciding whether to chunk (based on page count thresholds)
    * Splitting the PDF via :func:`split_pdf_by_page_range`
    * Dispatching chunks (sequentially or concurrently)
    * Reassembling results with correct page offsets
    * Per-chunk retry with back-off

    For documents below the chunking threshold, the full PDF bytes are passed
    to ``_parse_single_chunk_impl`` as a single chunk (no splitting overhead).
    All results consistently receive chunk-prefixed IDs (``c0_``), including
    single-chunk documents, to ensure downstream consumers see a uniform format.

    **Cross-chunk structure via overlap (issue #1961):**
    Each chunk's parse range is extended ``chunk_overlap`` pages beyond its core
    boundary on every interior side (see
    :func:`calculate_page_chunks_with_overlap`), so a structure that spans a
    chunk boundary is captured *whole* in at least one chunk. Reassembly then
    dedupes the duplicated overlap pages/annotations and re-links relationships
    and ``parent_id`` references across boundaries using the deduped global IDs
    (see :class:`ChunkReassembler`). Overlap must exceed the largest expected
    boundary-spanning structure; any residual orphans (a reference whose target
    fell outside every chunk's parse range) are logged + metered but never fatal.

    **Subclass note:** ``chunk_overlap`` defaults to ``DEFAULT_CHUNK_OVERLAP``
    (2). ``calculate_page_chunks_with_overlap`` requires
    ``chunk_overlap < max_pages_per_chunk``, so a subclass that sets
    ``max_pages_per_chunk`` <= ``DEFAULT_CHUNK_OVERLAP`` MUST pin
    ``chunk_overlap = 0`` (or raise ``max_pages_per_chunk``) or it will raise
    ``ValueError`` at parse time on the chunked path.
    """

    # ------------------------------------------------------------------
    # Chunking configuration (overridable by subclasses / settings)
    # ------------------------------------------------------------------

    # Opt into the chunked parse path (overrides BaseParser default). This is a
    # pure capability flag — never reassigned per instance — so it is ClassVar.
    supports_chunking: ClassVar[bool] = True

    # The numeric knobs below are deliberately NOT ClassVar: subclasses set them
    # per instance from injected settings (e.g. DoclingParser.__init__ assigns
    # self.max_pages_per_chunk = settings.max_pages_per_chunk). ClassVar would
    # make mypy reject those instance assignments.
    max_pages_per_chunk: int = DEFAULT_MAX_PAGES_PER_CHUNK
    min_pages_for_chunking: int = DEFAULT_MIN_PAGES_FOR_CHUNKING
    max_concurrent_chunks: int = DEFAULT_MAX_CONCURRENT_CHUNKS
    # Pages each chunk's parse range extends past its core boundary on every
    # interior side, so boundary-spanning structure survives in at least one
    # chunk. Reassembly dedupes the overlap and re-links cross-boundary refs.
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP
    # Intentionally low: per-chunk retries handle transient blips, while the
    # job runner can provide a second tier of retries for broader failures.
    chunk_retry_limit: int = DEFAULT_CHUNK_RETRY_LIMIT

    # ------------------------------------------------------------------
    # Abstract method – subclasses implement this
    # ------------------------------------------------------------------

    @abstractmethod
    def _parse_single_chunk_impl(
        self,
        document: DocumentInput,
        chunk_pdf_bytes: bytes,
        chunk_index: int,
        total_chunks: int,
        page_offset: int,
        **all_kwargs,
    ) -> Optional[OpenContractDocExport]:
        """
        Parse a single chunk of a PDF document.

        Args:
            document: The originating document (metadata; the bytes to parse
                are ``chunk_pdf_bytes``).
            chunk_pdf_bytes: Raw PDF bytes for this chunk only.
            chunk_index: 0-based index of this chunk.
            total_chunks: Total number of chunks for the document.
            page_offset: The global page offset for this chunk (i.e. the
                first page of this chunk in the original document).
            **all_kwargs: Merged pipeline + direct kwargs.

        Returns:
            ``OpenContractDocExport`` with page indices *local to the chunk*
            (0-based).  The base class handles re-indexing to global offsets.
        """
        ...

    # ------------------------------------------------------------------
    # Optional hook for subclasses – post-reassembly processing
    # ------------------------------------------------------------------

    def _post_reassemble_hook(
        self,
        document: DocumentInput,
        reassembled: OpenContractDocExport,
        pdf_bytes: bytes,
        **all_kwargs,
    ) -> OpenContractDocExport:
        """
        Hook called after chunk results are reassembled.

        Subclasses can override this to run document-wide post-processing
        that requires the full PDF bytes and complete result set (e.g. image
        extraction from the original PDF).

        The default implementation returns the result unchanged.
        """
        return reassembled

    # ------------------------------------------------------------------
    # Host-orchestrated chunking
    # ------------------------------------------------------------------
    # ``parse_pdf_bytes`` parses every chunk in this process. A host that fans
    # chunks out itself (across a task queue, say) makes the same parse from
    # three calls: plan_chunks, parse_chunk once per chunk, reassemble_chunks.

    def plan_chunks(self, pdf_bytes: bytes, *, label: str = "document") -> list[PageChunk]:
        """The page ranges a parse of ``pdf_bytes`` is split into.

        There is always at least one entry, and one entry means the document
        is parsed whole. Split each range with :func:`split_pdf_by_page_range`
        and pass its ``start`` as the chunk's ``page_offset``.

        Raises:
            DocumentParsingError: Permanent, for an unreadable PDF, a PDF with
                no pages or an invalid chunking configuration.
        """
        try:
            page_count = get_pdf_page_count(pdf_bytes)
        except ValueError as e:
            raise DocumentParsingError(
                f"Cannot determine page count for document {label}: {e}",
                is_transient=False,
            ) from e
        if page_count == 0:
            raise DocumentParsingError(
                f"The PDF for document {label} has no pages", is_transient=False
            )
        try:
            return calculate_page_chunks_with_overlap(
                page_count,
                self.max_pages_per_chunk,
                self.min_pages_for_chunking,
                overlap=self.chunk_overlap,
            )
        except ValueError as e:
            raise DocumentParsingError(str(e), is_transient=False) from e

    def parse_chunk(
        self,
        document: DocumentInput,
        chunk_pdf_bytes: bytes,
        *,
        chunk_index: int,
        total_chunks: int,
        page_offset: int,
        **direct_kwargs,
    ) -> Optional[OpenContractDocExport]:
        """Parse one planned chunk, once, with the settings a whole parse uses.

        There is no retry here: the host decides whether and when to retry,
        from the error's ``is_transient``. Returns ``None`` when the parser
        produced nothing for the chunk.
        """
        return self._parse_single_chunk_impl(
            document=document,
            chunk_pdf_bytes=chunk_pdf_bytes,
            chunk_index=chunk_index,
            total_chunks=total_chunks,
            page_offset=page_offset,
            **self.merge_kwargs(direct_kwargs),
        )

    def reassemble_chunks(
        self,
        document: DocumentInput,
        chunk_results: Iterable[OpenContractDocExport],
        page_offsets: Sequence[int],
        pdf_bytes: bytes,
        **direct_kwargs,
    ) -> OpenContractDocExport:
        """Merge chunk results, in chunk order, into the document's export.

        ``chunk_results`` may be a generator: results are merged one at a
        time, so a host can load each from its own storage without holding
        them all. ``pdf_bytes`` is the whole document, for the post-reassembly
        step (Docling's image extraction).
        """
        reassembler = ChunkReassembler()
        for index, chunk in enumerate(chunk_results):
            reassembler.add_chunk(chunk, page_offset=page_offsets[index], chunk_index=index)
        return self._post_reassemble_hook(
            document, reassembler.finalize(), pdf_bytes, **self.merge_kwargs(direct_kwargs)
        )

    # ------------------------------------------------------------------
    # Core implementation – replaces BaseParser._parse_document_impl
    # ------------------------------------------------------------------

    def _parse_document_impl(
        self, document: DocumentInput, **all_kwargs
    ) -> Optional[OpenContractDocExport]:
        """Parse a PDF document, automatically chunking large inputs."""
        return self.parse_pdf_bytes(bytes(document.data), document=document, **all_kwargs)

    def parse_pdf_bytes(
        self,
        pdf_bytes: bytes,
        *,
        document: Optional[DocumentInput] = None,
        **all_kwargs,
    ) -> Optional[OpenContractDocExport]:
        """
        Parse raw PDF bytes into an ``OpenContractDocExport``.

        Counts pages, decides whether to chunk, parses each chunk via
        :meth:`_parse_single_chunk_impl`, reassembles with correct global page
        offsets, and runs :meth:`_post_reassemble_hook` (e.g. image extraction).

        Args:
            pdf_bytes: Raw bytes of the PDF to parse.
            document: The originating document (for log labels and filenames).
                Synthesised from ``pdf_bytes`` when omitted.
            **all_kwargs: Merged pipeline + direct kwargs (``force_ocr``,
                ``extract_images``, ...).

        Returns:
            ``OpenContractDocExport`` with globally-indexed pages, or ``None``
            if the underlying chunk parse returned nothing.
        """
        if document is None:
            document = DocumentInput(data=pdf_bytes, filename="document.pdf")

        # Validate config eagerly — a misconfigured parser should fail
        # consistently regardless of document size.
        if self.max_concurrent_chunks <= 0:
            raise DocumentParsingError(
                f"max_concurrent_chunks must be > 0, got {self.max_concurrent_chunks}",
                is_transient=False,
            )

        chunks = self.plan_chunks(pdf_bytes, label=document.label)
        # The last chunk's parse range ends on the document's last page.
        page_count = chunks[-1].end

        if len(chunks) <= 1:
            # No chunking needed – parse the whole document in one shot
            logger.info(
                f"Document {document.label} has {page_count} pages, "
                "below chunking threshold – parsing as single request"
            )
            result = self._parse_chunk_with_retry(
                document=document,
                chunk_pdf_bytes=pdf_bytes,
                chunk_index=0,
                total_chunks=1,
                page_offset=0,
                **all_kwargs,
            )
            if result is not None:
                # Route through reassembly for consistent chunk-prefixed IDs,
                # even for single-chunk documents.
                result = _reassemble_chunk_results([result], [0])
                result = self._post_reassemble_hook(document, result, pdf_bytes, **all_kwargs)
            return result

        # Chunked parsing
        logger.info(
            f"Document {document.label} has {page_count} pages – splitting into "
            f"{len(chunks)} chunks (max {self.max_pages_per_chunk} pages each)"
        )

        # Parse chunks
        if self.max_concurrent_chunks <= 1:
            # Sequential: split lazily to reduce peak memory
            chunk_results = self._dispatch_sequential(
                document=document,
                chunks=chunks,
                pdf_bytes=pdf_bytes,
                total_chunks=len(chunks),
                **all_kwargs,
            )
        else:
            # Concurrent: pre-split all chunks (needed for upfront submission).
            # NOTE: This loads all chunk PDFs into memory simultaneously, unlike
            # sequential dispatch which splits lazily one at a time.  For very
            # large documents (e.g. 500 pages / 10 chunks) this is a meaningful
            # memory trade-off in exchange for parallel processing throughput.
            # Create a single PdfReader to avoid re-parsing the PDF per chunk.
            shared_reader = PdfReader(io.BytesIO(pdf_bytes))
            chunk_data: list[tuple[int, bytes, int]] = []
            for idx, chunk in enumerate(chunks):
                try:
                    chunk_bytes = split_pdf_by_page_range(
                        pdf_bytes, chunk.start, chunk.end, reader=shared_reader
                    )
                except ValueError as e:
                    raise DocumentParsingError(
                        f"Failed to split PDF for document {document.label}, "
                        f"chunk {idx} (pages {chunk.start}-{chunk.end}): {e}",
                        is_transient=False,
                    ) from e
                # page_offset is the parse ``start``: local page i is global page start+i.
                chunk_data.append((idx, chunk_bytes, chunk.start))

            chunk_results = self._dispatch_concurrent(
                document=document,
                chunk_data=chunk_data,
                total_chunks=len(chunks),
                **all_kwargs,
            )

        # Reassemble.
        # The reassembly offset for each chunk is its parse-range ``start`` —
        # NOT its ``core_start``. A chunk PDF split from the parse range
        # [start, end) has its local page i drawn from the original document's
        # page ``start + i``, so ``start`` is the only offset that maps local
        # pages back into global space (using ``core_start`` would misplace the
        # leading overlap pages by ``core_start - start``). The duplicate pages
        # and annotations that overlap introduces are removed in reassembly:
        # ChunkReassembler dedupes pages by global index and annotations by
        # signature, then re-links cross-boundary references. (This supersedes
        # the Phase-1 placeholder note that suggested offsetting by core_start.)
        page_offsets = [c.start for c in chunks]
        reassembled = _reassemble_chunk_results(chunk_results, page_offsets)

        logger.info(
            f"Document {document.label} reassembled: {reassembled['page_count']} pages, "
            f"{len(reassembled.get('labelled_text', []))} annotations, "
            f"{len(reassembled.get('relationships', []))} relationships"
        )

        # Post-reassembly hook (e.g. image extraction on full PDF)
        reassembled = self._post_reassemble_hook(document, reassembled, pdf_bytes, **all_kwargs)

        return reassembled

    # ------------------------------------------------------------------
    # Chunk dispatch (sequential or concurrent)
    # ------------------------------------------------------------------

    def _dispatch_sequential(
        self,
        document: DocumentInput,
        chunks: list[PageChunk],
        pdf_bytes: bytes,
        total_chunks: int,
        **all_kwargs,
    ) -> list[OpenContractDocExport]:
        """
        Parse chunks one at a time, splitting each from the source PDF lazily
        to avoid holding all chunk PDFs in memory simultaneously.
        """
        results: list[OpenContractDocExport] = []
        for chunk_index, chunk in enumerate(chunks):
            try:
                chunk_bytes = split_pdf_by_page_range(pdf_bytes, chunk.start, chunk.end)
            except ValueError as e:
                raise DocumentParsingError(
                    f"Failed to split PDF for document {document.label}, "
                    f"chunk {chunk_index} (pages {chunk.start}-{chunk.end}): {e}",
                    is_transient=False,
                ) from e

            result = self._parse_chunk_with_retry(
                document=document,
                chunk_pdf_bytes=chunk_bytes,
                chunk_index=chunk_index,
                total_chunks=total_chunks,
                page_offset=chunk.start,
                **all_kwargs,
            )
            if result is None:
                raise DocumentParsingError(
                    f"Chunk {chunk_index} returned None for document {document.label}",
                    is_transient=True,
                )
            results.append(result)
        return results

    def _dispatch_concurrent(
        self,
        document: DocumentInput,
        chunk_data: list[tuple[int, bytes, int]],
        total_chunks: int,
        **all_kwargs,
    ) -> list[OpenContractDocExport]:
        """
        Parse chunks concurrently using a thread pool.

        Results are collected and returned in original chunk order.
        """
        results: list[Optional[OpenContractDocExport]] = [None] * len(chunk_data)
        max_workers = min(self.max_concurrent_chunks, len(chunk_data))

        logger.info(
            f"Dispatching {len(chunk_data)} chunks for document {document.label} "
            f"with {max_workers} concurrent workers"
        )

        executor = ThreadPoolExecutor(max_workers=max_workers)
        try:
            future_to_index = {}
            for chunk_index, chunk_bytes, page_offset in chunk_data:
                future = executor.submit(
                    self._parse_chunk_with_retry,
                    document=document,
                    chunk_pdf_bytes=chunk_bytes,
                    chunk_index=chunk_index,
                    total_chunks=total_chunks,
                    page_offset=page_offset,
                    **all_kwargs,
                )
                future_to_index[future] = chunk_index

            for future in as_completed(future_to_index):
                chunk_index = future_to_index[future]
                exc = future.exception()
                if exc is not None:
                    if isinstance(exc, DocumentParsingError):
                        raise exc
                    raise DocumentParsingError(
                        f"Chunk {chunk_index} failed for document {document.label}: {exc}",
                        is_transient=True,
                    ) from exc

                result = future.result()
                if result is None:
                    raise DocumentParsingError(
                        f"Chunk {chunk_index} returned None for document {document.label}",
                        is_transient=True,
                    )
                results[chunk_index] = result
        finally:
            # Cancel queued chunks and wait for running ones, so no thread
            # holding this document outlives the call (the extractor serves
            # one document at a time and promises no document state after).
            executor.shutdown(wait=True, cancel_futures=True)

        # All None slots would have raised above; cast for type checkers.
        return cast(list[OpenContractDocExport], results)

    # ------------------------------------------------------------------
    # Per-chunk retry logic
    # ------------------------------------------------------------------

    def _parse_chunk_with_retry(
        self,
        document: DocumentInput,
        chunk_pdf_bytes: bytes,
        chunk_index: int,
        total_chunks: int,
        page_offset: int,
        **all_kwargs,
    ) -> Optional[OpenContractDocExport]:
        """
        Attempt to parse a single chunk with limited retries.

        On transient failure, retries up to ``chunk_retry_limit`` times with
        exponential back-off (5s base).  Permanent errors are re-raised
        immediately.
        """
        last_error: Optional[Exception] = None

        for attempt in range(1 + self.chunk_retry_limit):
            try:
                if attempt > 0:
                    backoff = min(5 * (2 ** (attempt - 1)), MAX_CHUNK_RETRY_BACKOFF_SECONDS)
                    logger.info(
                        f"Retrying chunk {chunk_index} for document {document.label} "
                        f"(attempt {attempt + 1}, backoff {backoff}s)"
                    )
                    time.sleep(backoff)

                return self._parse_single_chunk_impl(
                    document=document,
                    chunk_pdf_bytes=chunk_pdf_bytes,
                    chunk_index=chunk_index,
                    total_chunks=total_chunks,
                    page_offset=page_offset,
                    **all_kwargs,
                )

            except DocumentParsingError as e:
                last_error = e
                if not e.is_transient:
                    raise
                logger.warning(f"Chunk {chunk_index} transient error on attempt {attempt + 1}: {e}")

            except Exception as e:
                last_error = e
                logger.warning(
                    f"Chunk {chunk_index} unexpected error on attempt {attempt + 1}: {e}"
                )

        # All retries exhausted – raise so the caller can decide on a job-level retry
        raise DocumentParsingError(
            f"Chunk {chunk_index} for document {document.label} failed after "
            f"{1 + self.chunk_retry_limit} attempts: {last_error}",
            is_transient=True,
        )


# ======================================================================
# Reassembly – pure function, easy to test independently
# ======================================================================


def _reassemble_chunk_results(
    chunk_results: list[OpenContractDocExport],
    page_offsets: list[int],
) -> OpenContractDocExport:
    """Merge per-chunk results into one. Delegates to ChunkReassembler."""
    if not chunk_results:
        raise ValueError("Cannot reassemble empty chunk_results list")
    reassembler = ChunkReassembler()
    for idx, (chunk, offset) in enumerate(zip(chunk_results, page_offsets, strict=True)):
        reassembler.add_chunk(chunk, page_offset=offset, chunk_index=idx)
    return reassembler.finalize()
