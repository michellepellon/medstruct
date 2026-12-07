# Tests for the reader: a whole file sorted, read twice, compared, checked and returned.
# A scripted model gives invented answers; no request leaves the machine.
import dataclasses
import datetime
import hashlib
import io
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image, ImageDraw, ImageFont
from pydantic import ValidationError
from support.pdfs import make_pdf
from support.readings import complete
from support.scripted import ScriptedModel, request_of
from support.sorting import sort_of

import medstruct
import medstruct.reader
from medstruct import ABA, GENERAL, Extracted, FieldSpec, Kind, Reader, Specialty
from medstruct.errors import ModelError
from medstruct.kinds import critical_paths
from medstruct.kinds.base import Text
from medstruct.models import ModelAnswer
from medstruct.pages import load_file
from medstruct.result import (
    FieldInfo,
    FileResult,
    Models,
    OtherRead,
    PageInfo,
    Reason,
    Source,
    Usage,
)

AUTH = GENERAL.kind("authorization")
REFERRAL = GENERAL.kind("referral")


def entry(path, value, *, item=0, page=2, sure=True, status="read"):
    return {
        "path": path,
        "item": item,
        "value": value,
        "page": page,
        "handwritten": False,
        "sure": sure,
        "status": status,
    }


def partial(*entries, groups=()):
    """A reading exactly as scripted: what it leaves out, it leaves out."""
    return {"fields": list(entries), "groups": [{"path": p, "count": c} for p, c in groups]}


def reading(*entries, groups=(), kind=AUTH):
    """A reading of a kind as a model that follows the instructions gives it: the entries
    scripted, a blank entry for every other critical field, and a count for every list."""
    return complete(kind, partial(*entries, groups=groups))


def fields(*triples, groups=()):
    """A whole authorization reading of these (path, item, value) triples."""
    return reading(*(entry(p, v, item=i) for p, i, v in triples), groups=groups)


def without(whole, path):
    """A reading with every entry for one path taken out, as a read that never reported it."""
    return {**whole, "fields": [one for one in whole["fields"] if one["path"] != path]}


def left_out(document):
    """The fields and lists a document's reasons say a read did not report."""
    return [reason.field for reason in document.needs_review if reason.code == "not_reported"]


PDF = make_pdf([(425, 550)] * 3)
SORTED = sort_of([("cover_sheet", True)], [("authorization", True)], [("authorization", False)])
READ = fields(("decision", 0, "Approved"), ("member.id", 0, "W1234S6789"))


def test_a_file_read_from_end_to_end():
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": READ})
    result = Reader(model).read(PDF, source_id="abc-123")
    assert [(d.kind, d.pages) for d in result.documents] == [
        ("cover_sheet", [1]),
        ("authorization", [2, 3]),
    ]
    cover, authorization = result.documents
    assert cover.data is None and cover.needs_review == []
    assert authorization.data.decision == "approved" and authorization.needs_review == []
    assert authorization.fields["member.id"].page == 2
    assert result.source.id == "abc-123" and result.source.pages == 3
    assert result.usage.requests == 3
    assert [call.page_numbers for call in model.calls] == [[1, 2, 3], [2, 3], [2, 3]]


def test_a_disagreement_keeps_the_first_read_flagged_with_the_other_beside_it():
    other = fields(("decision", 0, "Approved"), ("member.id", 0, "W1234S6189"))
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": other})
    authorization = Reader(model).read(PDF).documents[1]
    assert authorization.data.member.id == "W1234S6789"
    info = authorization.fields["member.id"]
    assert info.confidence == "doubtful"
    assert info.other_reads == [OtherRead(step=3, status="read", value="W1234S6189")]
    assert authorization.needs_review == [
        Reason(code="reads_disagree", field="member.id", reason="the reads disagree", critical=True)
    ]


def test_an_other_document_always_needs_a_person():
    result = Reader(ScriptedModel([sort_of([("other", True)])])).read(make_pdf([(425, 550)]))
    assert result.documents[0].needs_review == [
        Reason(code="no_format", reason="no format for this kind of document")
    ]


def test_one_declined_document_does_not_spoil_the_rest():
    declined = ModelAnswer(data=None, declined=True, input_tokens=1, output_tokens=0)
    sorted_pages = sort_of([("referral", True)], [("authorization", True)])
    model = ScriptedModel(
        {"sort": sorted_pages, ("read", 1): declined, "read": READ, "verify": READ}
    )
    referral, authorization = Reader(model).read(make_pdf([(425, 550)] * 2)).documents
    assert referral.data is None
    assert referral.needs_review == [
        Reason(code="declined", reason="the model declined to read this document")
    ]
    assert authorization.data.decision == "approved" and authorization.needs_review == []


def test_with_ssn_reading_off_no_request_names_the_field():
    model = ScriptedModel(
        [sort_of([("referral", True)]), {"fields": [], "groups": []}, {"fields": [], "groups": []}]
    )
    Reader(model, read_ssn=False).read(make_pdf([(425, 550)]))
    assert all("coverages.subscriber_ssn" not in json.dumps(call.schema) for call in model.calls)


def test_a_page_that_fits_no_document_is_a_reason_on_the_file():
    result = Reader(
        ScriptedModel([{"pages": [{"page": 1, "turn": 0, "blank": False, "parts": []}]}])
    ).read(make_pdf([(425, 550)]))
    assert result.documents == [] and result.needs_review == [
        Reason(code="page_fits_no_document", reason="page 1 fits no document"),
        Reason(code="no_document", reason="the file holds no document"),
    ]


def test_a_file_whose_pages_are_all_blank_says_it_holds_no_document():
    result = Reader(ScriptedModel([sort_of([], [])])).read(make_pdf([(425, 550)] * 2))
    assert result.documents == []
    assert result.needs_review == [Reason(code="no_document", reason="the file holds no document")]


@pytest.mark.parametrize(
    ("kinds", "disposition"),
    [
        (["junk"], "spam"),
        (["junk", "junk"], "spam"),
        ([], "unknown"),
        (["other"], "unknown"),
        (["junk", "other"], "unknown"),
        (["other", "junk", "junk"], "unknown"),
        (["cover_sheet", "junk"], "mixed"),
        (["other", "authorization"], "mixed"),
        (["referral", "junk", "other"], "mixed"),
        (["cover_sheet"], "documents"),
        (["cover_sheet", "authorization", "memo"], "documents"),
    ],
)
def test_a_files_disposition_follows_from_the_kinds_of_its_documents(kinds, disposition):
    assert medstruct.reader.disposition_of(kinds, []) == disposition


@pytest.mark.parametrize(
    ("kinds", "codes", "disposition"),
    [
        (["junk"], ["blank_page_has_marks"], "unknown"),
        (["junk", "junk"], ["page_fits_no_document"], "unknown"),
        (["junk"], ["never_started"], "spam"),
        (["cover_sheet", "junk"], ["page_fits_no_document"], "mixed"),
        (["cover_sheet"], ["blank_page_has_marks"], "documents"),
        ([], ["page_fits_no_document", "no_document"], "unknown"),
    ],
)
def test_a_page_no_document_holds_keeps_a_junk_only_file_from_being_spam(kinds, codes, disposition):
    assert medstruct.reader.disposition_of(kinds, codes) == disposition


def test_a_junk_file_with_a_page_the_sort_left_out_is_unknown_not_spam():
    sorted_pages = {
        "pages": [
            {
                "page": 1,
                "turn": 0,
                "blank": False,
                "parts": [{"kind": "junk", "starts_document": True, "title": "", "summary": ""}],
            },
            {"page": 2, "turn": 0, "blank": False, "parts": []},
        ]
    }
    result = Reader(ScriptedModel([sorted_pages])).read(make_pdf([(425, 550)] * 2))
    assert [document.kind for document in result.documents] == ["junk"]
    assert [reason.code for reason in result.needs_review] == ["page_fits_no_document"]
    assert result.disposition == "unknown"


def test_a_junk_file_with_a_blank_page_that_has_marks_is_unknown_not_spam():
    written = page_with("Member ID: INV-778899", (100, 500))
    model = ScriptedModel([sort_of([("junk", True)], [])])
    result = Reader(model).read(pdf_of(Image.new("L", (850, 1100), 255), written))
    assert [reason.code for reason in result.needs_review] == ["blank_page_has_marks"]
    assert result.disposition == "unknown"


def test_the_reader_gives_each_file_its_disposition():
    one_page = make_pdf([(425, 550)])
    for sorted_pages, disposition in (
        (sort_of([("junk", True)]), "spam"),
        (sort_of([]), "unknown"),
        (sort_of([("other", True)]), "unknown"),
        (sort_of([("cover_sheet", True), ("junk", True)]), "mixed"),
        (sort_of([("cover_sheet", True)]), "documents"),
    ):
        result = Reader(ScriptedModel([sorted_pages])).read(one_page)
        assert result.disposition == disposition, sorted_pages


def test_a_specialty_without_junk_never_gives_spam():
    clinic = Specialty("clinic", "an invented clinic", (GENERAL.kind("other"),))
    result = Reader(ScriptedModel([sort_of([("other", True)])]), specialty=clinic).read(
        make_pdf([(425, 550)])
    )
    assert result.disposition == "unknown"


def test_a_blank_page_beside_a_document_raises_no_reason():
    model = ScriptedModel([sort_of([("cover_sheet", True)], [])])
    result = Reader(model).read(make_pdf([(425, 550)] * 2))
    assert [document.kind for document in result.documents] == ["cover_sheet"]
    assert result.needs_review == []


def pdf_of(*images):
    """A PDF with these images as its pages, at 200 dots per inch."""
    out = io.BytesIO()
    images[0].save(out, format="PDF", resolution=200.0, save_all=True, append_images=images[1:])
    return out.getvalue()


def page_with(text, at):
    """A white page with one line of text at a place, in about 10 point type."""
    page = Image.new("L", (850, 1100), 255)
    ImageDraw.Draw(page).text(at, text, fill=0, font=ImageFont.load_default(size=28))
    return page


def test_a_page_the_sort_calls_blank_that_has_marks_is_a_reason_on_the_file():
    written = page_with("Member ID: INV-778899", (100, 500))
    model = ScriptedModel([sort_of([("cover_sheet", True)], [])])
    result = Reader(model).read(pdf_of(Image.new("L", (850, 1100), 255), written))
    assert [document.kind for document in result.documents] == ["cover_sheet"]
    assert result.needs_review == [
        Reason(
            code="blank_page_has_marks",
            reason="page 2 was called blank and was not read, but it has marks on it",
        )
    ]
    blank = result.pages[1]
    assert blank.blank and blank.ink > 0.0005 and blank.ink == round(blank.ink, 5)
    # A reason on the file needs a person under either rule.
    assert result.needs_a_person(strict=False)


def test_a_blank_page_with_only_a_fax_header_line_raises_no_reason():
    header_only = page_with("11/16/2026 09:14  INVENTED CLINIC  PAGE 2/2", (20, 8))
    model = ScriptedModel([sort_of([("cover_sheet", True)], [])])
    result = Reader(model).read(pdf_of(Image.new("L", (850, 1100), 255), header_only))
    assert result.needs_review == [] and result.pages[1].blank and result.pages[1].ink == 0


def test_a_written_page_the_sort_does_not_call_blank_has_its_ink_recorded_and_no_reason():
    written = page_with("Member ID: INV-778899", (100, 500))
    result = Reader(ScriptedModel([sort_of([("cover_sheet", True)])])).read(pdf_of(written))
    assert result.needs_review == [] and result.pages[0].ink > 0.0005


def test_an_unreadable_critical_field_needs_a_person():
    unreadable = reading(entry("member.id", "", status="illegible"))
    model = ScriptedModel({"sort": SORTED, "read": unreadable, "verify": unreadable})
    authorization = Reader(model).read(PDF).documents[1]
    assert Reason(
        code="cannot_be_read", field="member.id", reason="cannot be read", critical=True
    ) in (authorization.needs_review)


# The decisions the brief leaves open.


class SizeRecorder(ScriptedModel):
    """A scripted model that also notes the width and height of every page it is shown."""

    def __init__(self, answers):
        super().__init__(answers)
        self.sizes = []

    def ask(self, *, pages, **rest):
        self.sizes.append([(page.width, page.height) for page in pages])
        return super().ask(pages=pages, **rest)


def test_both_reads_get_the_span_title_and_its_pages_turned_upright():
    sorted_pages = sort_of([("cover_sheet", True)], [("authorization", True)])
    sorted_pages["pages"][1]["turn"] = 90
    sorted_pages["pages"][1]["parts"][0]["title"] = "Notice of Approval"
    model = SizeRecorder([sorted_pages, READ, READ])
    Reader(model).read(make_pdf([(425, 550)] * 2))
    assert model.sizes[1:] == [[(550, 425)], [(550, 425)]]
    assert all("Notice of Approval" in call.instructions for call in model.calls[1:])


def test_a_verifying_read_is_sent_beside_the_first_and_unused_when_the_first_gave_none():
    model = ScriptedModel({"sort": SORTED, "read": {"wrong": 1}, "verify": READ})
    result = Reader(model).read(PDF)
    authorization = result.documents[1]
    # The first read was asked twice, as an answer that is not a reading is.
    assert [(s.id, s.action) for s in result.steps] == [
        (1, "sort"),
        (2, "read"),
        (3, "read"),
        (4, "verify"),
    ]
    assert authorization.data is None and authorization.steps == [2, 3, 4]
    assert authorization.needs_review == [
        Reason(code="unparsed", reason="the reading could not be parsed")
    ]


def test_the_second_read_asks_for_the_critical_fields_only():
    model = ScriptedModel(
        [sort_of([("referral", True)]), {"fields": [], "groups": []}, {"fields": [], "groups": []}]
    )
    Reader(model, read_ssn=False).read(make_pdf([(425, 550)]))
    verify = next(call for call in model.calls if request_of(call) == "verify")
    asked = verify.schema["properties"]["fields"]["items"]["properties"]["path"]["enum"]
    assert asked == critical_paths(GENERAL.kind("referral"))


def test_a_disagreement_on_a_blank_field_is_noted_on_the_blank_entry_page():
    first = reading(entry("decision", "Approved"), entry("member.id", "", page=3, status="blank"))
    second = reading(entry("decision", "Approved"), entry("member.id", "W1234S6789"))
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert authorization.data.member is None
    assert authorization.fields["member.id"] == FieldInfo(
        page=3,
        confidence="doubtful",
        other_reads=[OtherRead(step=3, status="read", value="W1234S6789")],
    )


def test_a_disagreement_on_a_field_the_first_read_never_saw_is_noted_on_the_second_reads_page():
    first = without(READ, "member.name")
    second = reading(
        entry("decision", "Approved"),
        entry("member.id", "W1234S6789"),
        entry("member.name", "Ana Ortiz", page=3),
    )
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert [(r.code, r.field) for r in authorization.needs_review] == [
        ("reads_disagree", "member.name"),
        ("not_reported", "member.name"),
    ]
    assert authorization.fields["member.name"] == FieldInfo(
        page=3,
        confidence="doubtful",
        other_reads=[OtherRead(step=3, status="read", value="Ana Ortiz")],
    )


def test_a_different_item_count_is_a_reason_only():
    first = reading(entry("decision", "Approved"), entry("services.description", "Therapy", item=1))
    second = reading(entry("decision", "Approved"), groups=[("services", 2)])
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert "services" not in authorization.fields
    assert authorization.needs_review == [
        Reason(
            code="item_counts_differ",
            field="services",
            reason="the reads found a different number of items",
            critical=True,
        )
    ]


def test_a_failed_verifying_read_is_a_reason_on_the_document():
    declined = ModelAnswer(data=None, declined=True, input_tokens=1, output_tokens=0)
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": READ, "verify": declined}))
        .read(PDF)
        .documents[1]
    )
    assert authorization.data.decision == "approved"
    assert authorization.needs_review == [
        Reason(code="verify_failed", reason="a verifying read failed")
    ]


def test_reasons_keep_the_order_they_are_made_in():
    first = reading(
        entry("notice_date", "soon"),
        entry("decision", "Approved"),
        entry("member.id", "W1234S6789"),
        entry("authorized_period.start", "2026-03-01"),
        entry("authorized_period.end", "2026-01-01"),
        entry("member.birth_date", "2019-05-04", sure=False),
    )
    second = reading(
        entry("decision", "Approved"),
        entry("member.id", "W1234S6189"),
        entry("authorized_period.start", "2026-03-01"),
        entry("authorized_period.end", "2026-01-01"),
    )
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert authorization.needs_review == [
        Reason(code="not_converted", field="notice_date", reason="could not be read as a date"),
        Reason(code="model_unsure", field="member.birth_date", reason="the model is unsure"),
        Reason(
            code="reads_disagree", field="member.id", reason="the reads disagree", critical=True
        ),
        Reason(
            code="start_after_end",
            field="authorized_period.start",
            reason="start is after end",
            critical=True,
        ),
    ]


def test_each_reason_appears_once():
    phone = entry("referring_provider.phone", "555-12 or 555-34", page=1)
    first = reading(phone, kind=REFERRAL)
    empty = reading(kind=REFERRAL)
    model = ScriptedModel({"sort": sort_of([("referral", True)]), "read": first, "verify": empty})
    referral = Reader(model).read(make_pdf([(425, 550)])).documents[0]
    assert referral.needs_review == [
        Reason(
            code="phone_not_ten_digits",
            field="referring_provider.phone",
            reason="phone number does not have ten digits",
        )
    ]


def test_today_is_taken_once_for_the_whole_file(monkeypatch):
    asked = []

    class Clock(datetime.date):
        @classmethod
        def today(cls):
            asked.append(1)
            return datetime.date(2020, 1, 1)

    monkeypatch.setattr(medstruct.reader, "date", Clock)

    def answer(call):
        if request_of(call) == "sort":
            return sort_of([("referral", True)], [("referral", True)])
        born = entry("patient.birth_date", "2021-06-01", page=call.page_numbers[0])
        return reading(born, kind=REFERRAL)

    documents = Reader(ScriptedModel(answer)).read(make_pdf([(425, 550)] * 2)).documents
    assert len(asked) == 1
    for document in documents:
        assert document.needs_review == [
            Reason(
                code="future_birth",
                field="patient.birth_date",
                reason="birth date is in the future",
                critical=True,
            )
        ]


def test_a_document_lists_every_page_when_only_twenty_were_read():
    pages = [[("authorization", True)]] + [[("authorization", False)]] * 20
    every_page = sort_of(*pages)["pages"]
    # The sort sees pages 1 to 20, then 20 and 21.
    windows = [{"pages": every_page[:20]}, {"pages": every_page[19:]}]
    model = ScriptedModel(
        {("sort", 1): windows[0], ("sort", 20): windows[1], "read": READ, "verify": READ}
    )
    authorization = Reader(model).read(make_pdf([(425, 550)] * 21)).documents[0]
    assert authorization.pages == list(range(1, 22))
    assert [call.page_numbers for call in model.calls if call.page_numbers[0] == 1][1:] == [
        list(range(1, 21))
    ] * 2
    assert authorization.needs_review == [
        Reason(code="pages_unread", reason="only the first 20 of 21 pages were read")
    ]


def test_the_sort_and_the_verifying_read_can_each_use_a_model_of_their_own():
    sorter = ScriptedModel([SORTED])
    first = ScriptedModel([READ])
    checker = ScriptedModel([READ])
    reader = Reader(first, sort_model=sorter, verifiers=[checker])
    authorization = reader.read(PDF).documents[1]
    assert authorization.data.decision == "approved" and authorization.needs_review == []
    assert [call.page_numbers for call in sorter.calls] == [[1, 2, 3]]
    assert "WHICH DOCUMENT" in first.calls[0].instructions and len(first.calls) == 1
    assert "FOR EACH FIELD, IN ORDER" in checker.calls[0].instructions
    assert len(checker.calls) == 1


def test_a_step_without_a_model_of_its_own_uses_the_main_model():
    main = ScriptedModel([READ, READ])
    sorter = ScriptedModel([SORTED])
    Reader(main, sort_model=sorter).read(PDF)
    assert len(sorter.calls) == 1 and len(main.calls) == 2
    main = ScriptedModel({"sort": SORTED, "read": READ})
    checker = ScriptedModel([READ])
    Reader(main, verifiers=[checker]).read(PDF)
    assert len(main.calls) == 2 and len(checker.calls) == 1


# A verifying read's doubt counts.

UNSURE = "the model is unsure"
MISFIT = Reason(code="fits_no_field", reason="an entry in the reading fits no field")


def test_a_field_the_second_read_finds_illegible_is_marked_when_the_first_left_it_blank():
    first = reading(entry("decision", "Approved"), entry("member.id", "", status="blank"))
    second = reading(
        entry("decision", "Approved"), entry("member.id", "", page=3, status="illegible")
    )
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert authorization.fields["member.id"] == FieldInfo(page=3, confidence="illegible")
    assert authorization.needs_review == [
        Reason(code="cannot_be_read", field="member.id", reason="cannot be read", critical=True)
    ]


def test_a_field_only_the_second_read_reports_as_illegible_is_marked():
    second = reading(
        entry("decision", "Approved"),
        entry("member.id", "W1234S6789"),
        entry("member.name", "", page=3, status="illegible"),
    )
    first = without(READ, "member.name")
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert authorization.fields["member.name"] == FieldInfo(page=3, confidence="illegible")
    assert Reason(
        code="cannot_be_read", field="member.name", reason="cannot be read", critical=True
    ) in (authorization.needs_review)


def test_a_value_both_reads_agree_on_is_doubtful_when_the_second_read_is_unsure():
    second = reading(entry("decision", "Approved"), entry("member.id", "W1234S6789", sure=False))
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": READ, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    info = authorization.fields["member.id"]
    assert info.confidence == "doubtful" and info.page == 2
    assert authorization.needs_review == [
        Reason(code="model_unsure", field="member.id", reason=UNSURE, critical=True)
    ]


def test_the_second_read_adds_no_doubt_the_first_already_gave():
    first = reading(entry("decision", "Approved"), entry("member.id", "W1234S6789", sure=False))
    second = reading(entry("decision", "Approved"), entry("member.id", "W1234S6789", sure=False))
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert authorization.fields["member.id"].confidence == "doubtful"
    assert authorization.needs_review == [
        Reason(code="model_unsure", field="member.id", reason=UNSURE, critical=True)
    ]


def test_an_entry_of_the_second_read_that_fits_no_field_is_a_reason():
    second = reading(*READ["fields"], entry("member.shoe_size", "9"))
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": READ, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert authorization.needs_review == [MISFIT]


def test_entries_that_fit_no_field_in_both_reads_are_one_reason():
    first = reading(*READ["fields"], entry("member.shoe_size", "9"))
    second = reading(*READ["fields"], entry("member.hat_size", "7"))
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert authorization.needs_review == [MISFIT]


def test_the_second_read_marks_nothing_in_a_list_whose_counts_differ():
    first = reading(entry("decision", "Approved"), groups=[("services", 0)])
    second = reading(
        entry("decision", "Approved"),
        entry("services.code", "", item=1, status="illegible"),
        entry("services.approved_quantity", "40", item=1, sure=False),
        groups=[("services", 1)],
    )
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": first, "verify": second}))
        .read(PDF)
        .documents[1]
    )
    assert not any(name.startswith("services") for name in authorization.fields)
    assert authorization.needs_review == [
        Reason(
            code="item_counts_differ",
            field="services",
            reason="the reads found a different number of items",
            critical=True,
        )
    ]


def test_a_path_that_was_not_asked_for_is_never_stored():
    ssn = entry("coverages.subscriber_ssn", "000-00-0000", item=1)
    answer = reading(
        entry("coverages.member_id", "M1", item=1), ssn, groups=[("coverages", 1)], kind=REFERRAL
    )
    model = ScriptedModel({"sort": sort_of([("referral", True)]), "read": answer, "verify": answer})
    referral = Reader(model, read_ssn=False).read(make_pdf([(425, 550)])).documents[0]
    assert referral.data.coverages[0].subscriber_ssn is None
    assert "coverages.1.subscriber_ssn" not in referral.fields
    assert "000-00-0000" not in referral.model_dump_json()
    assert MISFIT in referral.needs_review


@pytest.mark.parametrize(
    "options",
    [
        {"source_id": 12345},
        {"source_id": b"abc"},
    ],
    ids=["number id", "bytes id"],
)
def test_a_caller_value_of_the_wrong_type_is_refused_before_any_request(options):
    model = ScriptedModel([])
    with pytest.raises(TypeError) as caught:
        Reader(model).read(PDF, **options)
    assert model.calls == []
    assert "12345" not in str(caught.value) and "abc" not in str(caught.value)


def test_the_callers_source_id_comes_back_unchanged():
    result = Reader(ScriptedModel({"sort": SORTED, "read": READ, "verify": READ})).read(
        PDF, source_id="abc-123"
    )
    assert result.source.id == "abc-123"


def test_a_document_whose_reading_was_cut_short_says_so():
    cut = ModelAnswer(data=None, declined=False, input_tokens=1, output_tokens=1, cut_short=True)
    model = ScriptedModel({"sort": SORTED, "read": cut, "verify": READ})
    authorization = Reader(model).read(PDF).documents[1]
    # The first read is not asked again; the verifying read went out beside it.
    assert authorization.data is None and len(model.calls) == 3
    assert authorization.needs_review == [
        Reason(code="cut_short", reason="the model's answer was cut short")
    ]


def test_a_verifying_read_cut_short_is_a_failed_verifying_read():
    cut = ModelAnswer(data=None, declined=False, input_tokens=1, output_tokens=1, cut_short=True)
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": cut})
    authorization = Reader(model).read(PDF).documents[1]
    assert len(model.calls) == 3
    assert authorization.needs_review == [
        Reason(code="verify_failed", reason="a verifying read failed")
    ]


def test_a_two_digit_year_far_back_needs_a_person(monkeypatch):
    class Clock(datetime.date):
        @classmethod
        def today(cls):
            return datetime.date(2026, 11, 16)

    monkeypatch.setattr(medstruct.reader, "date", Clock)
    born = reading(*READ["fields"], entry("member.birth_date", "12/31/28"))
    authorization = (
        Reader(ScriptedModel({"sort": SORTED, "read": born, "verify": READ})).read(PDF).documents[1]
    )
    assert authorization.data.member.birth_date == datetime.date(1928, 12, 31)
    assert authorization.needs_review == [
        Reason(
            code="century_in_doubt",
            field="member.birth_date",
            reason="a two-digit year could be another century",
        )
    ]


# The specialty.


def test_a_reader_serves_the_general_specialty_unless_told_otherwise():
    assert Reader(ScriptedModel([])).specialty is GENERAL


def test_the_reader_hands_its_specialty_to_the_sort_and_both_reads():
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": READ})
    Reader(model, specialty=ABA).read(PDF)
    assert len(model.calls) == 3
    for call in model.calls:
        assert "a provider of ABA therapy" in call.instructions
    general = ScriptedModel({"sort": SORTED, "read": READ, "verify": READ})
    Reader(general).read(PDF)
    for call in general.calls:
        assert "a healthcare provider" in call.instructions
        assert "ABA" not in call.instructions


def test_only_a_specialty_with_a_code_table_flags_a_billing_code():
    line = fields(
        ("decision", 0, "Approved"), ("services.code", 1, "D0120"), groups=[("services", 1)]
    )
    flagged = Reader(
        ScriptedModel({"sort": SORTED, "read": line}), specialty=ABA, verifiers=[]
    ).read(PDF)
    assert [r.code for r in flagged.documents[1].needs_review] == ["code_not_listed"]
    general = Reader(ScriptedModel({"sort": SORTED, "read": line}), verifiers=[]).read(PDF)
    assert general.documents[1].needs_review == []


# The result explains itself.

TWO_DOCUMENTS = make_pdf([(425, 550)] * 3)
SORTED_TWO = sort_of([("cover_sheet", True)], [("authorization", True)], [("referral", True)])
AUTH_READ = reading(
    entry("decision", "Approved"),
    entry("member.id", "W1234S6789"),
    entry("payer", "Invented Health"),
)
AUTH_CHECK = reading(entry("decision", "approved"), entry("member.id", "w1234 s6789"))
REFERRAL_READ = reading(
    entry("service_requested", "Speech therapy", page=3),
    entry("patient.last_name", "Testwell", page=3),
    entry("referring_provider.phone", "303-555-0101", page=3),
    kind=REFERRAL,
)
REFERRAL_CHECK = reading(
    entry("service_requested", "Speech therapy", page=3),
    entry("patient.last_name", "TESTWELL", page=3),
    kind=REFERRAL,
)


def answered(data, request_id, tokens=(100, 10)):
    return ModelAnswer(
        data=data,
        declined=False,
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        request_id=request_id,
    )


def read_two_documents(**options):
    model = ScriptedModel(
        {
            "sort": answered(SORTED_TWO, "req-sort", (300, 30)),
            ("read", 2): answered(AUTH_READ, "req-read-2"),
            ("verify", 2): answered(AUTH_CHECK, "req-verify-2"),
            ("read", 3): answered(REFERRAL_READ, "req-read-3"),
            ("verify", 3): answered(REFERRAL_CHECK, "req-verify-3"),
        },
        name="invented-model",
    )
    return Reader(model, **options).read(TWO_DOCUMENTS, source_id="file-7")


def test_a_clean_file_of_two_documents_explains_every_value_and_every_step():
    result = read_two_documents()
    cover, authorization, referral = result.documents
    assert [d.confidence for d in result.documents] == ["unread", "confirmed", "confirmed"]
    assert {name: info.confidence for name, info in authorization.fields.items()} == {
        "decision": "confirmed",
        "member.id": "confirmed",
        "payer": "single",
    }
    assert {name: info.confidence for name, info in referral.fields.items()} == {
        "service_requested": "confirmed",
        "patient.last_name": "confirmed",
        "referring_provider.phone": "single",
    }
    assert [
        (s.id, s.action, s.document, s.pages, s.outcome, s.request_id) for s in result.steps
    ] == [
        (1, "sort", None, [1, 2, 3], "answered", "req-sort"),
        (2, "read", 2, [2], "answered", "req-read-2"),
        (3, "verify", 2, [2], "answered", "req-verify-2"),
        (4, "read", 3, [3], "answered", "req-read-3"),
        (5, "verify", 3, [3], "answered", "req-verify-3"),
    ]
    assert all(step.model == "invented-model" and step.seconds >= 0 for step in result.steps)
    assert (cover.steps, authorization.steps, referral.steps) == ([], [2, 3], [4, 5])
    assert result.usage == Usage(requests=5, input_tokens=700, output_tokens=70)
    assert all(not d.needs_review for d in result.documents[1:]) and not result.needs_review


def test_the_result_names_its_file_and_its_setup():
    result = read_two_documents()
    assert result.schema_version == "2.1"
    assert result.source == Source(
        id="file-7",
        sha256=hashlib.sha256(TWO_DOCUMENTS).hexdigest(),
        size=len(TWO_DOCUMENTS),
        media_type="application/pdf",
        pages=3,
    )
    setup = result.setup
    assert (setup.library, setup.specialty, setup.effort, setup.read_ssn) == (
        medstruct.__version__,
        "general",
        "high",
        True,
    )
    assert setup.models == Models(
        sort="invented-model", read="invented-model", verify=("invented-model",)
    )
    assert re.fullmatch("[0-9a-f]{64}", setup.digest)
    assert result.started_at.tzinfo is not None and result.started_at.utcoffset().seconds == 0
    assert 0 <= result.seconds < 60


def test_a_blank_page_and_a_turned_page_are_shown_as_the_sort_saw_them():
    sorted_pages = sort_of([("referral", True)], [])
    sorted_pages["pages"][0]["turn"] = 90
    empty = reading(kind=REFERRAL)
    model = ScriptedModel({"sort": sorted_pages, "read": empty, "verify": empty})
    result = Reader(model).read(make_pdf([(425, 550), (550, 425)]))
    drawn = load_file(make_pdf([(425, 550), (550, 425)])).pages
    assert result.pages == [
        PageInfo(
            number=1, width=425, height=550, sha256=drawn[0].sha256, turn=90, blank=False, ink=0
        ),
        PageInfo(
            number=2, width=550, height=425, sha256=drawn[1].sha256, turn=0, blank=True, ink=0
        ),
    ]


def test_the_json_of_a_result_reads_back_as_the_same_result():
    result = read_two_documents()
    # The data of a document comes back as plain values; everything else is the same.
    again = FileResult.model_validate_json(result.to_json())
    assert again.model_dump(exclude={"documents": {"__all__": {"data"}}}) == result.model_dump(
        exclude={"documents": {"__all__": {"data"}}}
    )
    assert json.loads(again.to_json()) == json.loads(result.to_json())


def test_a_declined_first_read_leaves_the_document_unread_and_says_so_in_its_step():
    declined = ModelAnswer(data=None, declined=True, input_tokens=5, output_tokens=0)
    model = ScriptedModel({"sort": SORTED, "read": declined, "verify": READ})
    result = Reader(model).read(PDF)
    authorization = result.documents[1]
    assert authorization.confidence == "unread" and authorization.data is None
    assert [r.code for r in authorization.needs_review] == ["declined"]
    reads = [step for step in result.steps if step.document == 2]
    assert (reads[0].action, reads[0].outcome) == ("read", "declined")
    assert authorization.steps == [step.id for step in reads]


def declined_as(category):
    """A refusal, with the category its model gives for it."""
    return ModelAnswer(
        data=None, declined=True, input_tokens=5, output_tokens=0, decline_category=category
    )


def test_a_declined_sort_window_fails_the_read_and_its_step_keeps_the_category():
    every_page = sort_of(*[[("cover_sheet", True)]] * 21)["pages"]
    model = ScriptedModel(
        {("sort", 1): {"pages": every_page[:20]}, ("sort", 20): declined_as("cyber")}
    )
    # One request at a time, so the first window has answered when the second declines.
    with pytest.raises(ModelError, match="^the model declined to sort the pages$") as raised:
        Reader(model, max_parallel=1).read(make_pdf([(425, 550)] * 21))
    assert [
        (s.id, s.action, s.pages[0], s.outcome, s.decline_category) for s in raised.value.steps
    ] == [(1, "sort", 1, "answered", None), (2, "sort", 20, "declined", "cyber")]


@pytest.mark.parametrize(
    ("declined", "reason"),
    [("read", "declined"), ("verify", "verify_failed")],
    ids=["first read", "verifying read"],
)
def test_a_declined_read_keeps_the_category_on_its_step_and_in_the_json(declined, reason):
    script = {"sort": SORTED, "read": READ, "verify": READ, declined: declined_as("bio")}
    result = Reader(ScriptedModel(script)).read(PDF)
    assert [r.code for r in result.documents[1].needs_review] == [reason]
    kept = {"sort": None, "read": None, "verify": None, declined: "bio"}
    assert {step.action: step.decline_category for step in result.steps} == kept
    # Every step says it in the JSON, null where no request was declined, and it reads back.
    assert {
        step["action"]: step["decline_category"] for step in json.loads(result.to_json())["steps"]
    } == kept
    assert FileResult.model_validate_json(result.to_json()).steps == result.steps


def test_free_text_a_model_gives_as_a_category_reaches_no_step():
    # Any model's answer is held to a short lower-case name, not only the Bedrock adapter's.
    free_text = declined_as("INVENTED words from a page")
    model = ScriptedModel({"sort": SORTED, "read": free_text, "verify": free_text})
    result = Reader(model).read(PDF)
    assert [(s.outcome, s.decline_category) for s in result.steps] == [
        ("answered", None),
        ("declined", None),
        ("declined", None),
    ]
    assert "INVENTED" not in result.to_json() + repr(result.steps) + repr(free_text)


def test_a_category_on_an_answer_that_was_not_declined_reaches_no_step():
    # Only a refusal has a category, so a step of any other outcome shows none.
    named = {"declined": False, "input_tokens": 5, "output_tokens": 1, "decline_category": "cyber"}
    script = {
        "sort": SORTED,
        "read": ModelAnswer(data=READ, **named),
        "verify": ModelAnswer(data=None, cut_short=True, **named),
    }
    result = Reader(ScriptedModel(script)).read(PDF)
    assert [(s.outcome, s.decline_category) for s in result.steps] == [
        ("answered", None),
        ("answered", None),
        ("cut_short", None),
    ]


def test_a_request_that_raised_is_a_failed_step():
    model = ScriptedModel(
        {"sort": SORTED, "read": READ, "verify": ModelError("the model request failed")}
    )
    result = Reader(model).read(PDF)
    verify = [step for step in result.steps if step.action == "verify"]
    assert [(s.outcome, s.input_tokens, s.request_id) for s in verify] == [("failed", 0, None)]
    assert result.documents[1].confidence == "doubtful"


def test_a_failed_step_keeps_the_endpoints_id_for_its_request():
    failed = ModelError("the model request failed", status=429, request_id="req-failed-verify")
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": failed})
    result = Reader(model).read(PDF)
    (verify,) = [step for step in result.steps if step.action == "verify"]
    assert (verify.outcome, verify.request_id) == ("failed", "req-failed-verify")


def test_a_field_whose_list_a_reason_names_is_doubtful():
    # One service line reported whole, under a count of two.
    first = reading(entry("decision", "Approved"), entry("services.code", "97153", item=1))
    first["groups"] = [
        {**group, "count": 2} if group["path"] == "services" else group for group in first["groups"]
    ]
    model = ScriptedModel({"sort": SORTED, "read": first, "verify": first})
    authorization = Reader(model).read(PDF).documents[1]
    codes = [r.code for r in authorization.needs_review]
    assert codes[0] == "count_and_items_differ" and set(codes[1:]) == {"not_reported"}
    # Each critical field of the line that was counted and never reported is named.
    assert left_out(authorization) == [
        f"services.2.{path.split('.')[1]}"
        for path in critical_paths(AUTH)
        if path.startswith("services.")
    ]
    assert authorization.fields["services.1.code"].confidence == "doubtful"
    assert authorization.fields["decision"].confidence == "confirmed"


def test_a_field_one_read_could_not_make_out_but_another_read_is_doubtful_not_illegible():
    first = reading(entry("decision", "Approved"), entry("member.id", "", status="illegible"))
    second = reading(entry("decision", "Approved"), entry("member.id", "W1234S6789"))
    model = ScriptedModel({"sort": SORTED, "read": first, "verify": second})
    authorization = Reader(model).read(PDF).documents[1]
    assert authorization.fields["member.id"].confidence == "doubtful"
    assert [r.code for r in authorization.needs_review] == ["reads_disagree"]


def test_without_a_verifying_read_nothing_is_confirmed():
    result = Reader(ScriptedModel({"sort": SORTED, "read": READ}), verifiers=[]).read(PDF)
    assert [step.action for step in result.steps] == ["sort", "read"]
    authorization = result.documents[1]
    assert authorization.confidence == "single"
    assert {info.confidence for info in authorization.fields.values()} == {"single"}
    assert result.setup.models.verify == ()


# The digest.


def digest_of(model_name="invented-model", **options):
    return Reader(ScriptedModel({}, name=model_name), **options).setup.digest


def test_two_readers_built_alike_have_one_digest():
    assert digest_of() == digest_of()
    assert digest_of(specialty=ABA, read_ssn=False) == digest_of(specialty=ABA, read_ssn=False)


@pytest.mark.parametrize(
    "options",
    [
        {"model_name": "another-model"},
        {"specialty": ABA},
        {"read_ssn": False},
        {"verifiers": []},
    ],
    ids=["model", "specialty", "read_ssn", "verifiers"],
)
def test_the_digest_changes_with_what_a_request_is_built_from(options):
    assert digest_of(**options) != digest_of()


def test_the_digest_changes_when_one_fields_note_changes():
    authorization = GENERAL.kind("authorization")
    fields = dict(authorization.fields)
    fields["payer"] = fields["payer"]._replace(note="the invented payer's name.")
    changed = dataclasses.replace(authorization, fields=fields)
    kinds = tuple(changed if k.name == "authorization" else k for k in GENERAL.kinds)
    specialty = Specialty("general", GENERAL.setting, kinds)
    assert digest_of(specialty=specialty) != digest_of()


# Readers that must agree.


def verifier(answer, name):
    return ScriptedModel({"verify": answer}, name=name)


THREE = reading(
    entry("decision", "Approved"),
    entry("member.id", "W1234S6789"),
    entry("member.name", "Juno Testwell"),
)


def test_by_default_the_main_model_verifies_once():
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": READ}, name="main")
    result = Reader(model).read(PDF)
    assert result.setup.models.verify == ("main",)
    assert [step.action for step in result.steps] == ["sort", "read", "verify"]


def test_one_verifier_of_three_that_disagrees_on_one_field_makes_only_that_field_doubtful():
    other = reading(
        entry("decision", "Approved"),
        entry("member.id", "W1234S6189"),
        entry("member.name", "Juno Testwell"),
    )
    verifiers = [verifier(THREE, "one"), verifier(other, "two"), verifier(THREE, "three")]
    model = ScriptedModel({"sort": SORTED, "read": THREE}, name="main")
    result = Reader(model, verifiers=verifiers).read(PDF)
    authorization = result.documents[1]
    assert [(s.id, s.action, s.model) for s in result.steps] == [
        (1, "sort", "main"),
        (2, "read", "main"),
        (3, "verify", "one"),
        (4, "verify", "two"),
        (5, "verify", "three"),
    ]
    assert authorization.steps == [2, 3, 4, 5]
    assert authorization.needs_review == [
        Reason(code="reads_disagree", field="member.id", reason="the reads disagree", critical=True)
    ]
    assert authorization.fields["member.id"].other_reads == [
        OtherRead(step=4, status="read", value="W1234S6189")
    ]
    assert {name: info.confidence for name, info in authorization.fields.items()} == {
        "decision": "confirmed",
        "member.id": "doubtful",
        "member.name": "confirmed",
    }
    assert authorization.confidence == "doubtful"
    assert result.setup.models.verify == ("one", "two", "three")


def test_one_verifier_of_two_that_fails_leaves_the_other_counting():
    failing = verifier(ModelError("the model request failed"), "failing")
    model = ScriptedModel({"sort": SORTED, "read": THREE})
    result = Reader(model, verifiers=[failing, verifier(THREE, "working")]).read(PDF)
    authorization = result.documents[1]
    assert authorization.needs_review == [
        Reason(code="verify_failed", reason="a verifying read failed")
    ]
    assert [(s.model, s.outcome) for s in result.steps if s.action == "verify"] == [
        ("failing", "failed"),
        ("working", "answered"),
    ]
    # The working verifier agreed, so its fields are confirmed; the document still needs a look.
    assert {info.confidence for info in authorization.fields.values()} == {"confirmed"}
    assert authorization.confidence == "doubtful"


def test_with_every_verifier_failing_no_field_is_confirmed():
    declined = ModelAnswer(data=None, declined=True, input_tokens=1, output_tokens=0)
    model = ScriptedModel({"sort": SORTED, "read": THREE})
    result = Reader(model, verifiers=[verifier(declined, "a"), verifier(declined, "b")]).read(PDF)
    authorization = result.documents[1]
    assert authorization.needs_review == [
        Reason(code="verify_failed", reason="a verifying read failed")
    ]
    assert {info.confidence for info in authorization.fields.values()} == {"single"}


def test_a_list_counted_differently_by_any_verifier_is_one_reason():
    first = reading(entry("decision", "Approved"), groups=[("services", 0)])
    more = reading(entry("decision", "Approved"), groups=[("services", 1)])
    model = ScriptedModel({"sort": SORTED, "read": first})
    result = Reader(
        model, verifiers=[verifier(first, "a"), verifier(more, "b"), verifier(more, "c")]
    )
    authorization = result.read(PDF).documents[1]
    assert authorization.needs_review == [
        Reason(
            code="item_counts_differ",
            field="services",
            reason="the reads found a different number of items",
            critical=True,
        )
    ]


# Requests side by side.


def test_max_parallel_must_allow_at_least_one_request():
    with pytest.raises(ValueError, match="max_parallel"):
        Reader(ScriptedModel({}), max_parallel=0)


class Gate:
    """Holds every request until `size` of them are in flight at once, or time runs out, and
    notes the most that ever were."""

    def __init__(self, size, answer, timeout=5):
        self._barrier = threading.Barrier(size, timeout=timeout)
        self._lock = threading.Lock()
        self._answer = answer
        self.flying = 0
        self.most = 0

    def __call__(self, call):
        with self._lock:
            self.flying += 1
            self.most = max(self.most, self.flying)
        try:
            self._barrier.wait()
        except threading.BrokenBarrierError:
            pass
        with self._lock:
            self.flying -= 1
        return self._answer(call)


def three_documents_answer(call):
    request = request_of(call)
    if request == "sort":
        return sort_of(*[[("authorization", True)]] * 3)
    # Each document is one page, and its fields are on it.
    page = call.page_numbers[0]
    return reading(
        entry("decision", "Approved", page=page), entry("member.id", "W1234S6789", page=page)
    )


def test_the_reads_of_every_document_run_side_by_side():
    # Three first reads and three verifying reads, all in flight at once.
    gate = Gate(6, three_documents_answer)
    model = ScriptedModel(
        lambda call: gate(call) if request_of(call) != "sort" else three_documents_answer(call)
    )
    result = Reader(model, max_parallel=6).read(make_pdf([(425, 550)] * 3))
    assert gate.most == 6
    assert [d.confidence for d in result.documents] == ["confirmed"] * 3


def test_no_more_requests_than_max_parallel_are_in_flight():
    # The gate opens only for three at once: the first request waits out its timeout, which
    # breaks the gate, and the rest pass at once.
    gate = Gate(3, three_documents_answer, timeout=0.3)
    model = ScriptedModel(
        lambda call: gate(call) if request_of(call) != "sort" else three_documents_answer(call)
    )
    Reader(model, max_parallel=2).read(make_pdf([(425, 550)] * 3))
    assert gate.most == 2


def test_the_sorts_windows_are_asked_side_by_side():
    every_page = sort_of(*[[("cover_sheet", True)]] * 21)["pages"]

    def answer(call):
        first, last = call.page_numbers[0], call.page_numbers[-1]
        return {"pages": every_page[first - 1 : last]}

    gate = Gate(2, answer)
    result = Reader(ScriptedModel(gate)).read(make_pdf([(425, 550)] * 21))
    assert gate.most == 2
    assert [(s.id, s.pages[0]) for s in result.steps] == [(1, 1), (2, 20)]


def test_the_result_does_not_depend_on_the_order_answers_arrive():
    def slow_first(call):
        # The first document's requests answer last.
        if request_of(call) != "sort" and call.page_numbers == [1]:
            time.sleep(0.2)
        return three_documents_answer(call)

    result = Reader(ScriptedModel(slow_first), max_parallel=6).read(make_pdf([(425, 550)] * 3))
    assert [(s.id, s.action, s.document) for s in result.steps] == [
        (1, "sort", None),
        (2, "read", 1),
        (3, "verify", 1),
        (4, "read", 2),
        (5, "verify", 2),
        (6, "read", 3),
        (7, "verify", 3),
    ]
    assert [d.steps for d in result.documents] == [[2, 3], [4, 5], [6, 7]]


def test_a_failed_first_read_raises_and_leaves_no_thread_and_no_request_waiting():
    def answer(call):
        request = request_of(call)
        if request == "sort":
            return sort_of(*[[("authorization", True)]] * 3)
        if request == "read" and call.page_numbers == [1]:
            raise ModelError("the model request failed")
        # Long enough for the reader to cancel what has not started.
        time.sleep(0.2)
        return READ

    model = ScriptedModel(answer)
    before = threading.active_count()
    with pytest.raises(ModelError):
        Reader(model, max_parallel=1).read(make_pdf([(425, 550)] * 3))
    assert threading.active_count() == before
    # With one request at a time, at most the verifying read queued behind the failed one ran.
    asked = [(request_of(call), call.page_numbers) for call in model.calls]
    assert asked[:2] == [("sort", [1, 2, 3]), ("read", [1])]
    assert len(asked) <= 3


def test_a_failed_sort_window_raises_and_leaves_no_thread_running():
    def answer(call):
        if call.page_numbers[0] == 20:
            raise ModelError("the model request failed")
        return sort_of(*[[("cover_sheet", True)]] * 20)

    before = threading.active_count()
    with pytest.raises(ModelError):
        Reader(ScriptedModel(answer)).read(make_pdf([(425, 550)] * 21))
    assert threading.active_count() == before


def test_one_reader_reads_several_files_in_several_threads_at_once():
    def answer(call):
        request = request_of(call)
        pages = len(call.page_numbers)
        if request == "sort":
            # File n has n pages, each an authorization of its own.
            return sort_of(*[[("authorization", True)]] * pages)
        number = call.page_numbers[0]
        return reading(
            entry("decision", "Approved", page=number),
            entry("member.id", f"W{number}", page=number),
        )

    reader = Reader(ScriptedModel(answer), max_parallel=3)
    files = {n: make_pdf([(425, 550)] * n) for n in (1, 2, 3, 4)}
    start = threading.Barrier(len(files), timeout=10)

    def read(n):
        start.wait()
        return n, reader.read(files[n], source_id=f"file-{n}")

    with ThreadPoolExecutor(max_workers=len(files)) as pool:
        results = dict(pool.map(read, files))
    for n, result in results.items():
        assert result.source.id == f"file-{n}" and result.source.pages == n
        assert [d.data.member.id for d in result.documents] == [f"W{p}" for p in range(1, n + 1)]
        assert len(result.steps) == 1 + 2 * n
        assert [s.id for s in result.steps] == list(range(1, 2 * n + 2))


# A reader's settings do not change once it is built.


@pytest.mark.parametrize(
    ("name", "value"),
    [("specialty", ABA), ("max_parallel", 1), ("setup", None)],
)
def test_a_readers_settings_cannot_be_changed(name, value):
    reader = Reader(ScriptedModel({}))
    with pytest.raises(AttributeError):
        setattr(reader, name, value)


def test_two_results_of_one_reader_carry_equal_setups_neither_can_change():
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": READ})
    reader = Reader(model)
    one, two = reader.read(PDF), reader.read(PDF)
    assert one.setup == two.setup == reader.setup
    with pytest.raises(ValidationError):
        one.setup.read_ssn = False
    with pytest.raises(ValidationError):
        one.setup.models.verify = ("another",)
    with pytest.raises(AttributeError):
        one.setup.models.verify.append("another")
    assert two.setup.models.verify == ("scripted",) and two.setup.read_ssn is True


def test_a_field_a_verifier_reads_twice_with_two_values_is_not_confirmed():
    twice = reading(
        entry("decision", "Approved"),
        entry("member.id", "W1234S6789"),
        entry("member.id", "W1234S6189"),
    )
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": twice})
    authorization = Reader(model).read(PDF).documents[1]
    assert [(r.code, r.field) for r in authorization.needs_review] == [("read_twice", "member.id")]
    assert authorization.fields["member.id"].confidence == "doubtful"
    assert authorization.fields["decision"].confidence == "confirmed"


class _Note(Extracted):
    words: Text = None


NOTE = Kind(
    "note",
    "an invented note.",
    _Note,
    {"words": FieldSpec("text", note="the words.")},
    {},
    reading="A note is an invented page of words.",
)


def test_a_kind_with_no_critical_field_is_not_verified_and_is_single():
    clinic = Specialty("clinic", "an invented clinic", (NOTE, GENERAL.kind("other")))
    answer = reading(entry("words", "Invented words", page=1), kind=NOTE)
    model = ScriptedModel({"sort": sort_of([("note", True)]), "read": answer})
    result = Reader(model, specialty=clinic).read(make_pdf([(425, 550)]))
    assert [step.action for step in result.steps] == ["sort", "read"]
    (note,) = result.documents
    assert note.confidence == "single" and note.fields["words"].confidence == "single"
    assert note.needs_review == []


def test_once_a_first_read_fails_no_request_that_has_not_started_is_sent():
    lock = threading.Lock()
    started = []
    failed_at = []

    def answer(call):
        request = request_of(call)
        if request == "sort":
            return sort_of(*[[("authorization", True)]] * 6)
        with lock:
            started.append(time.monotonic())
        if request == "read" and call.page_numbers == [3]:
            with lock:
                failed_at.append(time.monotonic())
            raise ModelError("the model request failed")
        time.sleep(0.2)
        return READ

    with pytest.raises(ModelError, match="the model request failed"):
        Reader(ScriptedModel(answer), max_parallel=4).read(make_pdf([(425, 550)] * 6))
    # Twelve requests were due; only those under way when the read failed were sent.
    assert len(started) < 12
    assert all(when <= failed_at[0] for when in started)


def test_once_a_sort_window_fails_no_other_window_is_sent():
    def answer(call):
        if call.page_numbers[0] == 20:
            raise ModelError("the model request failed")
        time.sleep(0.2)
        return sort_of(*[[("cover_sheet", True)]] * 20)

    model = ScriptedModel(answer)
    with pytest.raises(ModelError, match="the model request failed"):
        Reader(model, max_parallel=1).read(make_pdf([(425, 550)] * 60))
    # One request at a time: window 1, then window 2 fails; windows 3 and 4 are never sent.
    assert [call.page_numbers[0] for call in model.calls] == [1, 20]


# A read that reports nothing has confirmed nothing.


def test_a_verifying_answer_that_reports_nothing_confirms_nothing():
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": partial()})
    authorization = Reader(model).read(PDF).documents[1]
    # Every critical field outside a list, and each list that holds one, in the kind's order.
    assert left_out(authorization) == [
        "decision",
        "identifiers",
        "member.name",
        "member.id",
        "authorized_period.start",
        "authorized_period.end",
        "total.quantity",
        "total.unit",
        "services",
    ]
    assert all(r.critical for r in authorization.needs_review if r.code == "not_reported")
    assert authorization.confidence == "doubtful" and authorization.needs_a_person(strict=False)
    assert {info.confidence for info in authorization.fields.values()} == {"doubtful"}


def test_with_no_verifier_what_the_first_read_leaves_out_is_a_reason_too():
    bare = partial(entry("decision", "Approved"), entry("member.id", "W1234S6789"))
    model = ScriptedModel({"sort": SORTED, "read": bare})
    authorization = Reader(model, verifiers=[]).read(PDF).documents[1]
    assert left_out(authorization) == [
        "identifiers",
        "member.name",
        "authorized_period.start",
        "authorized_period.end",
        "total.quantity",
        "total.unit",
        "services",
    ]
    assert authorization.confidence == "doubtful"


def test_a_critical_field_both_reads_leave_out_is_one_reason_and_not_confirmed():
    both = without(READ, "member.name")
    model = ScriptedModel({"sort": SORTED, "read": both, "verify": both})
    authorization = Reader(model).read(PDF).documents[1]
    assert authorization.needs_review == [
        Reason(
            code="not_reported",
            field="member.name",
            reason="a read did not report it",
            critical=True,
        )
    ]
    assert authorization.confidence == "doubtful"
    # No read gave the field a page, so it has no entry; the reason carries the doubt.
    assert "member.name" not in authorization.fields
    assert authorization.fields["member.id"].confidence == "confirmed"


def test_a_field_one_read_reports_blank_and_the_other_leaves_out_is_noted_on_the_blank_entry():
    first = complete(AUTH, without(READ, "member.name"), page=3)
    model = ScriptedModel({"sort": SORTED, "read": first, "verify": without(READ, "member.name")})
    authorization = Reader(model).read(PDF).documents[1]
    assert [(r.code, r.field) for r in authorization.needs_review] == [
        ("not_reported", "member.name")
    ]
    assert authorization.fields["member.name"] == FieldInfo(page=3, confidence="doubtful")


def test_two_reads_that_both_report_every_critical_field_blank_or_not_confirm():
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": READ})
    authorization = Reader(model).read(PDF).documents[1]
    assert authorization.needs_review == [] and authorization.confidence == "confirmed"
    assert {name: info.confidence for name, info in authorization.fields.items()} == {
        "decision": "confirmed",
        "member.id": "confirmed",
    }


# A field no read could make out always has a reason.


def test_a_field_that_is_not_critical_and_cannot_be_read_has_a_reason_that_is_not_critical():
    first = reading(*READ["fields"], entry("denial_reason", "", status="illegible"))
    model = ScriptedModel({"sort": SORTED, "read": first, "verify": READ})
    authorization = Reader(model).read(PDF).documents[1]
    assert authorization.needs_review == [
        Reason(code="cannot_be_read", field="denial_reason", reason="cannot be read")
    ]
    assert authorization.fields["denial_reason"].confidence == "illegible"
    # The document is in doubt, so the strict rule sends it to a person; the looser one does
    # not, since the reason is not critical.
    assert authorization.confidence == "doubtful"
    assert authorization.needs_a_person() and not authorization.needs_a_person(strict=False)


# A page the read was not shown.

NOT_SHOWN = "its page is not one the read was shown"


def test_a_field_on_a_page_the_read_was_not_shown_gets_a_reason_and_keeps_its_page():
    # The authorization is on pages 2 and 3. Page 1 is the cover sheet's, and 10**12 is no page.
    first = reading(
        entry("decision", "Approved"),
        entry("member.id", "W1234S6789", page=10**12),
        entry("payer", "Invented Health", page=1),
        entry("notes", "Invented note", page=3),
    )
    model = ScriptedModel({"sort": SORTED, "read": first, "verify": READ})
    authorization = Reader(model).read(PDF).documents[1]
    assert authorization.needs_review == [
        Reason(code="page_not_shown", field="member.id", reason=NOT_SHOWN, critical=True),
        Reason(code="page_not_shown", field="payer", reason=NOT_SHOWN),
    ]
    assert {name: (info.page, info.confidence) for name, info in authorization.fields.items()} == {
        "decision": (2, "confirmed"),
        "member.id": (10**12, "doubtful"),
        "payer": (1, "doubtful"),
        "notes": (3, "single"),
    }


def test_a_field_on_a_page_of_a_long_document_that_was_not_sent_gets_the_reason_too():
    pages = [[("authorization", True)]] + [[("authorization", False)]] * 20
    every_page = sort_of(*pages)["pages"]
    windows = [{"pages": every_page[:20]}, {"pages": every_page[19:]}]
    first = reading(entry("decision", "Approved", page=20), entry("member.id", "W1", page=21))
    model = ScriptedModel(
        {("sort", 1): windows[0], ("sort", 20): windows[1], "read": first, "verify": first}
    )
    authorization = Reader(model).read(make_pdf([(425, 550)] * 21)).documents[0]
    # Page 21 is the document's, but only its first 20 pages went to the reads.
    assert [(r.code, r.field) for r in authorization.needs_review] == [
        ("pages_unread", None),
        ("page_not_shown", "member.id"),
    ]


# Which verifying reads counted.


def test_a_document_names_the_verifying_reads_whose_answers_were_compared():
    # Three verifiers: one answers, one gives an answer that fits on its second try, and one
    # never gives an answer that fits. Each sends its request or requests as the same action.
    unusable = {"wrong": 1}
    verifiers = [
        verifier(READ, "at once"),
        ScriptedModel({"verify": [unusable, READ]}, name="second try"),
        ScriptedModel({"verify": [unusable, unusable]}, name="never"),
    ]
    model = ScriptedModel({"sort": SORTED, "read": READ}, name="main")
    result = Reader(model, verifiers=verifiers).read(PDF)
    authorization = result.documents[1]
    assert [(s.id, s.model, s.outcome) for s in result.steps if s.action == "verify"] == [
        (3, "at once", "answered"),
        (4, "second try", "answered"),
        (5, "second try", "answered"),
        (6, "never", "answered"),
        (7, "never", "answered"),
    ]
    # The steps alone do not say which answers were usable; the document does.
    assert authorization.verified_by == [3, 5]
    assert authorization.steps == [2, 3, 4, 5, 6, 7]
    assert [r.code for r in authorization.needs_review] == ["verify_failed"]
    assert authorization.fields["member.id"].confidence == "confirmed"


@pytest.mark.parametrize(
    "answer",
    [
        ModelError("the model request failed"),
        ModelAnswer(data=None, declined=True, input_tokens=1, output_tokens=0),
        ModelAnswer(data=None, declined=False, input_tokens=1, output_tokens=1, cut_short=True),
    ],
    ids=["failed", "declined", "cut short"],
)
def test_a_verifying_read_that_gave_no_reading_is_not_among_those_that_counted(answer):
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": answer})
    authorization = Reader(model).read(PDF).documents[1]
    assert authorization.verified_by == [] and authorization.steps == [2, 3]


def test_no_document_is_verified_by_a_read_when_no_field_was_verified():
    result = Reader(ScriptedModel({"sort": SORTED, "read": READ}), verifiers=[]).read(PDF)
    assert [document.verified_by for document in result.documents] == [[], []]
    # A first read that gave no reading leaves nothing to compare a verifying read with.
    model = ScriptedModel({"sort": SORTED, "read": {"wrong": 1}, "verify": READ})
    assert Reader(model).read(PDF).documents[1].verified_by == []


def test_the_reads_that_counted_come_back_from_the_json():
    model = ScriptedModel({"sort": SORTED, "read": READ, "verify": READ})
    result = Reader(model).read(PDF)
    assert result.documents[1].verified_by == [3]
    again = FileResult.model_validate_json(result.to_json())
    assert again.documents[1].verified_by == [3]
    assert json.loads(result.to_json())["documents"][1]["verified_by"] == [3]


# A failed read hands out its steps.


def test_a_failed_first_read_hands_out_the_steps_the_read_had_sent():
    failed = ModelError("the model request failed", status=429, request_id="req-read")
    model = ScriptedModel(
        {"sort": answered(SORTED, "req-sort", (300, 30)), "read": failed, "verify": READ},
        name="invented-model",
    )
    # One request at a time, so the verifying read behind the failed first read is never sent.
    with pytest.raises(ModelError) as raised:
        Reader(model, max_parallel=1).read(PDF)
    assert [
        (s.id, s.action, s.model, s.document, s.pages, s.outcome, s.input_tokens, s.request_id)
        for s in raised.value.steps
    ] == [
        (1, "sort", "invented-model", None, [1, 2, 3], "answered", 300, "req-sort"),
        (2, "read", "invented-model", 2, [2, 3], "failed", 0, "req-read"),
    ]
    assert (raised.value.status, raised.value.request_id) == (429, "req-read")
    assert raised.value.__context__ is None and raised.value.__cause__ is None


def test_a_failed_sort_hands_out_its_step_whether_the_request_or_the_answer_failed():
    with pytest.raises(ModelError) as raised:
        Reader(ScriptedModel([ModelError("the model request failed")])).read(PDF)
    assert [(s.id, s.action, s.outcome) for s in raised.value.steps] == [(1, "sort", "failed")]
    # An answer that cannot be used is an answered request all the same.
    with pytest.raises(ModelError) as raised:
        Reader(ScriptedModel([{"pages": "not a list"}])).read(PDF)
    assert [(s.id, s.action, s.outcome) for s in raised.value.steps] == [(1, "sort", "answered")]


def test_requests_under_way_when_a_read_failed_are_among_the_steps_handed_out():
    def answer(call):
        request = request_of(call)
        if request == "sort":
            return sort_of(*[[("authorization", True)]] * 2)
        if request == "read" and call.page_numbers == [1]:
            time.sleep(0.1)
            raise ModelError("the model request failed")
        return READ

    with pytest.raises(ModelError) as raised:
        Reader(ScriptedModel(answer), max_parallel=4).read(make_pdf([(425, 550)] * 2))
    steps = raised.value.steps
    # Numbered as a result numbers them: the sort, then each document's reads in order.
    assert [(s.id, s.action, s.document, s.outcome) for s in steps] == [
        (1, "sort", None, "answered"),
        (2, "read", 1, "failed"),
        (3, "verify", 1, "answered"),
        (4, "read", 2, "answered"),
        (5, "verify", 2, "answered"),
    ]


# When each request started.


def test_each_step_says_when_its_request_was_sent_from_the_start_of_the_read():
    def answer(call):
        # Each request takes a while, so the order of the starts shows.
        time.sleep(0.05)
        return SORTED if request_of(call) == "sort" else READ

    result = Reader(ScriptedModel(answer)).read(PDF)
    sort, read, verify = result.steps
    assert 0 <= sort.started <= sort.started + sort.seconds
    # The reads are sent side by side, once the sort has answered.
    for step in (read, verify):
        assert step.started >= sort.started + sort.seconds - 0.002
        assert step.started + step.seconds <= result.seconds + 0.002
    assert abs(read.started - verify.started) < 0.04
    # To the millisecond, in the result and in its JSON.
    assert all(step.started == round(step.started, 3) for step in result.steps)
    assert [step["started"] for step in json.loads(result.to_json())["steps"]] == [
        step.started for step in result.steps
    ]


def test_a_request_asked_again_starts_after_the_one_it_repeats_ended():
    def answer(call):
        time.sleep(0.02)
        return SORTED if request_of(call) == "sort" else {"wrong": 1}

    result = Reader(ScriptedModel(answer), verifiers=[]).read(PDF)
    _, first, again = result.steps
    assert (first.action, again.action) == ("read", "read")
    assert again.started >= first.started + first.seconds - 0.002
