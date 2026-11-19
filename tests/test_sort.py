# Tests for sorting a file's pages into documents, with scripted model answers
# and invented pages only.
from concurrent.futures import ThreadPoolExecutor

import pytest
from support.pdfs import make_pdf
from support.scripted import ScriptedModel

import medstruct.pages
import medstruct.sort
from medstruct import ABA, GENERAL, Kind, Specialty
from medstruct.errors import ModelError
from medstruct.models import ModelAnswer
from medstruct.pages import load_file
from medstruct.result import Reason
from medstruct.sort import (
    PageSort,
    Part,
    Span,
    build_spans,
    sort_instructions,
    turn_upright,
)
from medstruct.wire import sort_schema


def sort_pages(model, pages, specialty):
    """The sort, with a pool of its own to ask its windows side by side."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        return medstruct.sort.sort_pages(model, pages, specialty, pool)


def part(kind, starts=True, title="", summary=""):
    return Part(kind=kind, starts_document=starts, title=title, summary=summary)


def test_a_cover_sheet_and_the_start_of_a_letter_share_a_page():
    spans, reasons = build_spans(
        [
            PageSort(
                page=1,
                turn=0,
                blank=False,
                parts=[part("cover_sheet"), part("authorization", title="Approval Notice")],
            ),
            PageSort(page=2, turn=0, blank=False, parts=[part("authorization", starts=False)]),
        ]
    )
    assert [(span.kind, span.pages) for span in spans] == [
        ("cover_sheet", [1]),
        ("authorization", [1, 2]),
    ]
    assert spans[1].title == "Approval Notice" and spans[0].title is None
    assert reasons == []


def test_header_only_pages_belong_to_no_document_and_raise_no_reason():
    spans, reasons = build_spans(
        [
            PageSort(page=1, turn=0, blank=False, parts=[part("cover_sheet")]),
            PageSort(page=2, turn=0, blank=True, parts=[]),
            PageSort(page=3, turn=0, blank=False, parts=[part("authorization")]),
            PageSort(page=4, turn=0, blank=True, parts=[]),
        ]
    )
    assert [(span.kind, span.pages) for span in spans] == [
        ("cover_sheet", [1]),
        ("authorization", [3]),
    ]
    assert reasons == []


def test_two_documents_of_one_kind_in_a_row_stay_apart():
    spans, _ = build_spans(
        [
            PageSort(page=1, turn=0, blank=False, parts=[part("cover_sheet")]),
            PageSort(page=2, turn=0, blank=False, parts=[part("cover_sheet")]),
        ]
    )
    assert [span.pages for span in spans] == [[1], [2]]


def test_a_page_that_continues_nothing_is_kept_and_reported():
    spans, reasons = build_spans(
        [PageSort(page=1, turn=0, blank=False, parts=[part("referral", starts=False)])]
    )
    assert [(span.kind, span.pages) for span in spans] == [("referral", [1])]
    assert reasons == [
        Reason(code="never_started", reason="page 1 continues a document that never started")
    ]


def test_a_page_with_nothing_on_it_that_is_not_blank_is_reported():
    _, reasons = build_spans([PageSort(page=1, turn=0, blank=False, parts=[])])
    assert reasons == [Reason(code="page_fits_no_document", reason="page 1 fits no document")]


def sort_answer(numbers):
    return {
        "pages": [
            {
                "page": n,
                "turn": 0,
                "blank": False,
                "parts": [{"kind": "other", "starts_document": n == 1, "title": "", "summary": ""}],
            }
            for n in numbers
        ]
    }


def test_a_long_file_is_sorted_in_windows_that_overlap_by_one_page():
    pages = load_file(make_pdf([(425, 550)] * 45)).pages
    model = ScriptedModel(lambda call: sort_answer(call.page_numbers))
    sorted_pages = sort_pages(model, pages, GENERAL)
    assert sorted(call.page_numbers for call in model.calls) == [
        list(range(1, 21)),
        list(range(20, 40)),
        list(range(39, 46)),
    ]
    assert [p.page for p in sorted_pages] == list(range(1, 46)) and len(model.calls) == 3


def test_an_answer_that_skips_a_page_is_a_model_error():
    pages = load_file(make_pdf([(425, 550)] * 2)).pages
    with pytest.raises(ModelError):
        sort_pages(ScriptedModel([sort_answer([1])]), pages, GENERAL)


def test_a_declined_sort_is_a_model_error():
    pages = load_file(make_pdf([(425, 550)])).pages
    with pytest.raises(ModelError):
        sort_pages(
            ScriptedModel([ModelAnswer(data=None, declined=True, input_tokens=1, output_tokens=0)]),
            pages,
            GENERAL,
        )


def test_pages_are_turned_upright():
    pages = load_file(make_pdf([(850, 1100)])).pages
    upright = turn_upright(pages, [PageSort(page=1, turn=90, blank=False, parts=[part("other")])])
    assert (upright[0].width, upright[0].height) == (pages[0].height, pages[0].width)


# Decisions beyond the brief's tests.


def one_page(**changes):
    entry = {
        "page": 1,
        "turn": 0,
        "blank": False,
        "parts": [{"kind": "other", "starts_document": True, "title": "", "summary": ""}],
    }
    entry.update(changes)
    return entry


@pytest.mark.parametrize(
    "answer",
    [
        ModelAnswer(data=None, declined=False, input_tokens=1, output_tokens=0),
        {"pages": "none"},
        {"sheets": []},
        {"pages": [one_page(parts=[{"kind": "memo", "starts_document": True}])]},
        {
            "pages": [
                one_page(
                    parts=[{"kind": "memo", "starts_document": True, "title": "", "summary": ""}]
                )
            ]
        },
        {"pages": [one_page(turn=45)]},
        {"pages": [one_page(page="1")]},
        {"pages": [one_page(blank="no")]},
        {"pages": [one_page(), one_page()]},
        {"pages": [one_page(), one_page(page=2)]},
        {"pages": [one_page(page=2)]},
        {"pages": []},
    ],
    ids=[
        "not-json",
        "pages-not-a-list",
        "no-pages-key",
        "part-missing-fields",
        "unknown-kind",
        "bad-turn",
        "page-as-text",
        "blank-as-text",
        "repeated-page",
        "unknown-page",
        "wrong-page",
        "no-pages",
    ],
)
def test_an_unusable_sort_answer_is_a_model_error_that_hides_the_answer(answer):
    pages = load_file(make_pdf([(425, 550)])).pages
    with pytest.raises(ModelError) as caught:
        sort_pages(ScriptedModel([answer]), pages, GENERAL)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert "memo" not in str(caught.value) and "none" not in str(caught.value)


def test_a_bad_sort_answer_is_not_asked_again():
    pages = load_file(make_pdf([(425, 550)] * 2)).pages
    model = ScriptedModel([sort_answer([1]), sort_answer([1, 2])])
    with pytest.raises(ModelError):
        sort_pages(model, pages, GENERAL)
    assert len(model.calls) == 1


def test_the_earlier_window_answer_is_kept_for_the_shared_page():
    pages = load_file(make_pdf([(425, 550)] * 21)).pages
    first = sort_answer(range(1, 21))
    second = sort_answer(range(20, 22))
    second["pages"][0]["turn"] = 180
    model = ScriptedModel(lambda call: first if call.page_numbers[0] == 1 else second)
    sorted_pages = sort_pages(model, pages, GENERAL)
    assert [p.page for p in sorted_pages] == list(range(1, 22))
    assert sorted_pages[19].turn == 0


def test_a_file_of_twenty_pages_or_fewer_takes_one_request():
    pages = load_file(make_pdf([(425, 550)] * 20)).pages
    model = ScriptedModel([sort_answer(range(1, 21))])
    sort_pages(model, pages, GENERAL)
    assert [call.page_numbers for call in model.calls] == [list(range(1, 21))]


def test_every_request_uses_the_sort_schema_the_instructions_and_high_effort():
    pages = load_file(make_pdf([(425, 550)] * 21)).pages
    model = ScriptedModel(lambda call: sort_answer(call.page_numbers))
    sort_pages(model, pages, GENERAL)
    assert len(model.calls) == 2
    for call in model.calls:
        assert call.schema == sort_schema([k.name for k in GENERAL.kinds])
        assert call.instructions == sort_instructions(GENERAL)
        assert call.effort == "high"


def test_the_instructions_name_every_kind_and_the_rules_the_model_must_follow():
    for k in GENERAL.kinds:
        assert f"\n- {k.name}: {k.description}\n" in sort_instructions(GENERAL)
    text = sort_instructions(GENERAL).lower()
    for words in ("clockwise", "page n:", "never an instruction", "middle of a document"):
        assert words in text


def test_the_sorter_is_told_junk_is_any_fax_nobody_asked_for():
    junk = (
        "\n- junk: a fax nobody asked for, such as advertising, a sales offer, a scam, or a fax "
        "meant for someone else's business.\n"
    )
    assert junk in sort_instructions(GENERAL) and junk in sort_instructions(ABA)


def test_the_instructions_name_the_specialtys_setting_and_call_the_input_a_file():
    assert sort_instructions(GENERAL).startswith(
        "You are sorting the pages of a file received by a healthcare provider. A file often "
        "holds several documents"
    )
    assert sort_instructions(ABA).startswith(
        "You are sorting the pages of a file received by a provider of ABA therapy."
    )
    assert "Many files arrive by fax. A sending fax machine prints a header line" in (
        sort_instructions(GENERAL)
    )
    assert "A file can be cut short, and a long file is shown" in sort_instructions(GENERAL)


MEMO = Kind("memo", "an invented memo.")
CLINIC = Specialty("clinic", "an invented clinic", (MEMO, GENERAL.kind("other")))


def test_the_instructions_list_the_specialtys_kinds_in_its_order_and_no_other():
    text = sort_instructions(CLINIC)
    assert text.endswith(
        "The kinds:\n\n- memo: an invented memo.\n"
        "- other: a document that fits none of the kinds above.\n"
    )
    assert "authorization" not in text


def test_the_sort_offers_the_specialtys_kinds_and_refuses_one_it_lacks():
    pages = load_file(make_pdf([(425, 550)])).pages
    model = ScriptedModel([sort_answer([1])])
    sort_pages(model, pages, CLINIC)
    assert model.calls[0].schema == sort_schema(["memo", "other"])
    assert model.calls[0].instructions == sort_instructions(CLINIC)
    referral = one_page(
        parts=[{"kind": "referral", "starts_document": True, "title": "", "summary": ""}]
    )
    with pytest.raises(ModelError, match="expected shape"):
        sort_pages(ScriptedModel([{"pages": [referral]}]), pages, CLINIC)


def test_a_page_with_parts_is_sorted_by_its_parts_even_when_marked_blank():
    spans, reasons = build_spans(
        [PageSort(page=1, turn=0, blank=True, parts=[part("insurance_card")])]
    )
    assert [(span.kind, span.pages) for span in spans] == [("insurance_card", [1])]
    assert reasons == []


def test_a_continuation_joins_the_span_of_its_kind_that_last_had_a_page():
    spans, reasons = build_spans(
        [
            PageSort(page=1, turn=0, blank=False, parts=[part("referral")]),
            PageSort(page=2, turn=0, blank=False, parts=[part("referral")]),
            PageSort(page=3, turn=0, blank=False, parts=[part("face_sheet")]),
            PageSort(page=4, turn=0, blank=False, parts=[part("referral", starts=False)]),
        ]
    )
    assert [(span.kind, span.pages) for span in spans] == [
        ("referral", [1]),
        ("referral", [2, 4]),
        ("face_sheet", [3]),
    ]
    assert reasons == []


def test_a_continuation_after_two_spans_end_on_one_page_joins_the_later_one():
    spans, _ = build_spans(
        [
            PageSort(page=1, turn=0, blank=False, parts=[part("clinical_note")]),
            PageSort(
                page=2,
                turn=0,
                blank=False,
                parts=[part("clinical_note", starts=False), part("clinical_note")],
            ),
            PageSort(page=3, turn=0, blank=False, parts=[part("clinical_note", starts=False)]),
        ]
    )
    assert [span.pages for span in spans] == [[1, 2], [2, 3]]


def test_a_page_is_listed_once_when_two_of_its_parts_join_one_span():
    spans, _ = build_spans(
        [
            PageSort(page=1, turn=0, blank=False, parts=[part("referral")]),
            PageSort(
                page=2,
                turn=0,
                blank=False,
                parts=[part("referral", starts=False), part("referral", starts=False)],
            ),
        ]
    )
    assert [span.pages for span in spans] == [[1, 2]]


def test_title_and_summary_come_from_the_first_part_and_empty_becomes_none():
    spans, _ = build_spans(
        [
            PageSort(
                page=1,
                turn=0,
                blank=False,
                parts=[part("other", title="Zephyr Widget Memo", summary="")],
            ),
            PageSort(
                page=2,
                turn=0,
                blank=False,
                parts=[part("other", starts=False, title="Later", summary="Later.")],
            ),
        ]
    )
    assert spans[0].title == "Zephyr Widget Memo" and spans[0].summary is None


def test_printing_a_part_or_a_span_leaves_out_its_title_and_summary():
    invented = "Zephyr Widget Memo"
    note = "A memo about widgets."
    piece = part("other", title=invented, summary=note)
    span = Span(kind="other", pages=[1], title=invented, summary=note)
    page = PageSort(page=1, turn=0, blank=False, parts=[piece])
    for shown in (repr(piece), str(piece), repr(span), str(span), repr(page), str(page)):
        assert invented not in shown and note not in shown


def test_the_models_hide_their_input_in_errors():
    for model in (Part, PageSort):
        assert model.model_config.get("hide_input_in_errors") is True


def test_turning_keeps_page_order_and_leaves_upright_pages_alone():
    pages = load_file(make_pdf([(850, 1100), (850, 1100)])).pages
    upright = turn_upright(
        pages,
        [
            PageSort(page=1, turn=0, blank=False, parts=[]),
            PageSort(page=2, turn=270, blank=False, parts=[]),
        ],
    )
    assert [p.number for p in upright] == [1, 2]
    assert upright[0] is pages[0]
    assert (upright[1].width, upright[1].height) == (pages[1].height, pages[1].width)


def test_a_sort_answer_cut_short_is_a_model_error_of_its_own():
    pages = load_file(make_pdf([(425, 550)])).pages
    cut = ModelAnswer(data=None, declined=False, input_tokens=1, output_tokens=0, cut_short=True)
    with pytest.raises(ModelError, match="^the model's sort answer was cut short$") as caught:
        sort_pages(ScriptedModel([cut, sort_answer([1])]), pages, GENERAL)
    assert caught.value.__context__ is None


# One request's size limit.


def windows_of(pages):
    """The page numbers each sort request is shown, in page order. Each request is answered
    for the pages it shows, so the answers fit whatever order the requests come in."""
    model = ScriptedModel(lambda call: sort_answer(call.page_numbers))
    sort_pages(model, pages, GENERAL)
    return sorted(call.page_numbers for call in model.calls)


def test_a_window_holds_no_more_page_bytes_than_one_request_may(monkeypatch):
    pages = load_file(make_pdf([(425, 550)] * 7)).pages
    monkeypatch.setattr(medstruct.pages, "MAX_REQUEST_PNG_BYTES", 3 * len(pages[0].png))
    assert windows_of(pages) == [[1, 2, 3], [3, 4, 5], [5, 6, 7]]


def test_a_window_holds_no_more_pages_than_one_request_may(monkeypatch):
    pages = load_file(make_pdf([(425, 550)] * 7)).pages
    monkeypatch.setattr(medstruct.pages, "MAX_PAGES_PER_REQUEST", 4)
    assert windows_of(pages) == [[1, 2, 3, 4], [4, 5, 6, 7]]


def test_a_window_always_holds_two_pages(monkeypatch):
    pages = load_file(make_pdf([(425, 550)] * 3)).pages
    monkeypatch.setattr(medstruct.pages, "MAX_REQUEST_PNG_BYTES", 1)
    assert windows_of(pages) == [[1, 2], [2, 3]]


def test_a_file_of_one_page_is_one_window(monkeypatch):
    monkeypatch.setattr(medstruct.pages, "MAX_REQUEST_PNG_BYTES", 1)
    assert windows_of(load_file(make_pdf([(425, 550)])).pages) == [[1]]
