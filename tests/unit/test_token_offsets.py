"""Per-token character offsets (G5) and their compact-PAWLs encoding."""

from doc_chipper.utils.compact_pawls import compact_pawls_pages, expand_pawls_pages
from doc_chipper.utils.pdf_token_extraction import extract_pawls_tokens_from_pdf
from doc_chipper.utils.token_offsets import assign_token_offsets
from tests.helpers import SAMPLE_PDF_FILE_ONE_PATH


def _export(content, *pages):
    return {
        "content": content,
        "pawls_file_content": [
            {
                "page": {"width": 100, "height": 100, "index": i},
                "tokens": [{"x": 0, "y": 0, "width": 1, "height": 1, "text": t} for t in page],
            }
            for i, page in enumerate(pages)
        ],
    }


def _tokens(export):
    return [t for page in export["pawls_file_content"] for t in page["tokens"]]


def _check_offsets(export):
    for token in _tokens(export):
        if "char_start" in token:
            assert export["content"][token["char_start"] : token["char_end"]] == token["text"]


def test_joined_content_gets_exact_offsets():
    export = _export("Hello world\nthe end", ["Hello", "world"], ["the", "end"])
    assert assign_token_offsets(export) == 4
    assert [(t["char_start"], t["char_end"]) for t in _tokens(export)] == [
        (0, 5),
        (6, 11),
        (12, 15),
        (16, 19),
    ]


def test_repeated_words_align_in_order():
    export = _export("the cat and the hat", ["the", "cat", "and", "the", "hat"])
    assign_token_offsets(export)
    assert [t["char_start"] for t in _tokens(export)] == [0, 4, 8, 12, 16]


def test_markup_between_tokens_resyncs_on_a_two_token_anchor():
    export = _export("## Section One\n\n| Price | 10 |", ["Section", "One", "Price", "10"])
    assert assign_token_offsets(export) == 4
    _check_offsets(export)


def test_tokens_missing_from_content_get_no_offsets():
    export = _export("alpha beta gamma", ["alpha", "HEADER", "beta", "gamma"])
    assign_token_offsets(export)
    tokens = _tokens(export)
    assert "char_start" not in tokens[1]
    assert [t.get("char_start") for t in (tokens[0], tokens[2], tokens[3])] == [0, 6, 11]
    _check_offsets(export)


def test_a_lone_common_word_does_not_resync():
    # "the" appears later but nothing anchors it there, so it stays unassigned.
    export = _export("intro text continues and the rest", ["missing", "the", "absent"])
    assign_token_offsets(export)
    assert all("char_start" not in t for t in _tokens(export))


def test_parser_supplied_offsets_are_kept_and_validated():
    export = _export("aa bb", ["aa", "bb"])
    tokens = _tokens(export)
    tokens[0]["char_start"] = 0
    tokens[1]["char_start"] = 99  # wrong: recomputed
    assign_token_offsets(export)
    assert (tokens[0]["char_start"], tokens[0]["char_end"]) == (0, 2)
    assert (tokens[1]["char_start"], tokens[1]["char_end"]) == (3, 5)


def test_image_and_blank_tokens_are_skipped():
    export = _export("word", ["word"])
    export["pawls_file_content"][0]["tokens"].insert(
        0, {"x": 0, "y": 0, "width": 1, "height": 1, "text": "", "is_image": True}
    )
    assert assign_token_offsets(export) == 1
    assert "char_start" not in _tokens(export)[0]


def test_no_content_is_a_no_op():
    assert assign_token_offsets({"content": "", "pawls_file_content": []}) == 0
    assert assign_token_offsets({"pawls_file_content": {"v": 2, "p": []}, "content": "x"}) == 0


def test_real_pdf_tokens_all_align():
    pages, *_, content = extract_pawls_tokens_from_pdf(SAMPLE_PDF_FILE_ONE_PATH.read_bytes())
    export = {"content": content, "pawls_file_content": pages}
    total = sum(1 for t in _tokens(export) if t["text"].strip())
    assert total > 50
    assert assign_token_offsets(export) == total
    _check_offsets(export)


def test_compact_pawls_carries_offsets_in_a_parallel_array():
    export = _export("Hello world", ["Hello", "world"], ["unmatched"])
    assign_token_offsets(export)
    compact = compact_pawls_pages(export["pawls_file_content"])
    assert compact["p"][0]["o"] == [0, 6]
    assert "o" not in compact["p"][1]  # no offsets on the page: no array
    # Token arrays keep their positional shape.
    assert compact["p"][0]["t"][0] == [0.0, 0.0, 1.0, 1.0, "Hello"]

    expanded = expand_pawls_pages(compact)
    assert expanded[0]["tokens"][1]["char_start"] == 6
    assert expanded[0]["tokens"][1]["char_end"] == 11
    assert "char_start" not in expanded[1]["tokens"][0]


def test_compact_offsets_with_gaps_and_bad_arrays():
    compact = {"v": 2, "p": [{"w": 1, "h": 1, "t": [[0, 0, 1, 1, "a"], [0, 0, 1, 1, "b"]]}]}
    compact["p"][0]["o"] = [None, 2]
    tokens = expand_pawls_pages(compact)[0]["tokens"]
    assert "char_start" not in tokens[0] and tokens[1]["char_end"] == 3
    compact["p"][0]["o"] = [0]  # wrong length: ignored
    assert all("char_start" not in t for t in expand_pawls_pages(compact)[0]["tokens"])


def test_negative_or_out_of_range_preset_offsets_are_recomputed():
    export = _export("alpha beta", ["alpha", "beta"])
    tokens = _tokens(export)
    tokens[1]["char_start"] = -4  # content[-4:0] slicing trick must not pass
    tokens[0]["char_start"] = True
    assign_token_offsets(export)
    assert (tokens[0]["char_start"], tokens[1]["char_start"]) == (0, 6)
    compact = {"v": 2, "p": [{"w": 1, "h": 1, "t": [[0, 0, 1, 1, "a"]], "o": [-1]}]}
    assert "char_start" not in expand_pawls_pages(compact)[0]["tokens"][0]
