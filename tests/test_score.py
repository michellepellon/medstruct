# Tests for scoring: readings compared with hand-checked answers, counted field by field.
# All data is invented; only the folder tests use a scripted model.
import functools
import json
import os
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError
from support.images import make_image
from support.pdfs import make_pdf
from support.readings import complete
from support.results import file_result
from support.scripted import ScriptedModel

import medstruct.score
from medstruct import GENERAL, Document, Kind, MedstructError, Reader, Specialty
from medstruct.errors import ModelError
from medstruct.kinds import paths_for
from medstruct.reasons import (
    CANNOT_BE_READ,
    ITEM_COUNTS_DIFFER,
    MODEL_UNSURE,
    NOT_REPORTED,
    PAGE_FITS_NO_DOCUMENT,
    READS_DISAGREE,
    VERIFY_FAILED,
)
from medstruct.result import FieldInfo, Reason, Step, Usage
from medstruct.score import (
    AnswerDocument,
    Counts,
    FieldOutcome,
    ScoreReport,
    Tally,
    answers_from,
    check_answers,
    score_folder,
)
from medstruct.stats import upper_bound
from medstruct.wire import Entry, Reading, to_document_data

# Every test here scores in the kinds of the general specialty.
load_answers = functools.partial(medstruct.score.load_answers, specialty=GENERAL)


def score_file(result, answers, **named):
    """Score a result against answers built by hand, which are checked on the way, once, as
    the answers of a file are."""
    checked = check_answers(answers, specialty=GENERAL)
    return medstruct.score.score_file(result, checked, specialty=GENERAL, **named)


def read_document(kind_name, pages, values, *, reasons=()):
    """A Document as the reader would return it, built from {path: value}, with no verifying
    read: a field a reason names, or whose list a reason names, is doubtful, and any other
    is single.

    A list item is named with its number after the list: "services.2.code".
    """
    entries = []
    for name, value in values.items():
        parts = name.split(".")
        item = int(parts.pop(1)) if len(parts) > 2 and parts[1].isdigit() else 0
        entries.append(
            Entry(
                path=".".join(parts),
                item=item,
                value=value,
                page=pages[0],
                handwritten=False,
                sure=True,
                status="read",
            )
        )
    of_kind = GENERAL.kind(kind_name)
    data, noted, converted = to_document_data(
        of_kind,
        Reading(entries=entries, groups=[]),
        today=date(2026, 11, 16),
        paths=paths_for(of_kind),
    )
    needs_review = [*converted, *reasons]
    named = {reason.field for reason in needs_review}
    return Document(
        kind=kind_name,
        pages=pages,
        data=data,
        fields={
            name: FieldInfo(
                page=one.page,
                printed=one.printed,
                confidence="doubtful" if {name, name.split(".")[0]} & named else "single",
            )
            for name, one in noted.items()
        },
        needs_review=needs_review,
        confidence="doubtful" if needs_review else "single",
    )


def line(field, outcome, *, kind="authorization", critical=True, reasons=(), document_reasons=()):
    """One field's outcome, for a report built by hand."""
    return FieldOutcome(
        file=1,
        document=1,
        kind=kind,
        field=field,
        critical=critical,
        outcome=outcome,
        confidence="doubtful" if reasons else "single",
        reasons=list(reasons),
        pages=[1],
        document_reasons=list(document_reasons),
    )


def result_of(*documents, usage=None):
    return file_result(documents, usage=usage)


def test_documents_pair_by_the_pages_they_share_each_used_once():
    result = file_result(
        [
            Document(confidence="unread", kind="cover_sheet", pages=[1]),
            Document(confidence="unread", kind="authorization", pages=[1, 2, 3]),
        ]
    )
    report = score_file(
        result,
        [
            AnswerDocument(kind="authorization", pages=[2, 3], data={}),
            AnswerDocument(kind="cover_sheet", pages=[1], data=None),
        ],
    )
    assert (
        report.documents_matched,
        report.documents_extra,
        report.documents_missed,
        report.wrong_kind,
    ) == (2, 0, 0, 0)


def test_documents_that_share_no_page_are_extra_and_missed():
    result = result_of(Document(confidence="unread", kind="cover_sheet", pages=[1]))
    report = score_file(result, [AnswerDocument(kind="cover_sheet", pages=[2], data=None)])
    assert (report.documents_matched, report.documents_extra, report.documents_missed) == (0, 1, 1)


def test_the_four_outcomes_of_a_field():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6789", "member.name": "Maya Ortiz", "payer": "Northfield Health Plan"},
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"member": {"id": "w1234-s6789", "name": "Maya Ortis"}, "notice_date": "2026-11-02"},
    )
    by_field = score_file(file_result([read], pages=1, usage=Usage()), [answer]).by_field()
    assert by_field["authorization:member.id"].right == 1
    assert by_field["authorization:member.name"].wrong == 1
    assert by_field["authorization:notice_date"].missed == 1
    assert by_field["authorization:payer"].made_up == 1


def test_values_are_compared_in_the_form_of_their_type():
    read = read_document(
        "authorization",
        [1],
        {"notice_date": "11/02/2026", "total.quantity": "1.5", "decision": "Approved"},
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"notice_date": "2026-11-02", "total": {"quantity": "1.50"}, "decision": "approved"},
    )
    by_field = score_file(result_of(read), [answer]).by_field()
    for path in ("notice_date", "total.quantity", "decision"):
        assert by_field[f"authorization:{path}"] == Counts(right=1)


def test_list_items_pair_by_position():
    read = read_document(
        "authorization",
        [1],
        {"services.1.code": "97153", "services.2.code": "97155", "services.3.code": "97156"},
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"services": [{"code": "97153"}, {"code": "97151"}]},
    )
    counts = score_file(result_of(read), [answer]).by_field()["authorization:services.code"]
    assert counts == Counts(right=1, wrong=1, made_up=1, silent_errors=2)


def test_an_item_only_the_answer_has_is_missed_for_each_of_its_values():
    read = read_document("authorization", [1], {"services.1.code": "97153"})
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"services": [{"code": "97153"}, {"code": "97155", "unit": "hours"}]},
    )
    by_field = score_file(result_of(read), [answer]).by_field()
    # Both fields are critical and no reason points at the second line, so nobody is asked to
    # look for what it holds.
    assert by_field["authorization:services.code"] == Counts(right=1, missed=1, silent_errors=1)
    assert by_field["authorization:services.unit"] == Counts(missed=1, silent_errors=1)


def test_a_wrong_critical_field_that_nobody_flagged_is_a_silent_error():
    answer = AnswerDocument(kind="authorization", pages=[1], data={"member": {"id": "W1234S6789"}})
    silent = read_document("authorization", [1], {"member.id": "W1234S6189"})
    caught = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6189"},
        reasons=[MODEL_UNSURE.about("member.id", critical=True)],
    )

    def score(doc):
        report = score_file(file_result([doc], pages=1, usage=Usage()), [answer])
        return report.by_field()["authorization:member.id"]

    assert (score(silent).silent_errors, score(silent).flagged) == (1, 0)
    assert (score(caught).silent_errors, score(caught).flagged) == (0, 1)


def test_a_wrong_field_that_is_not_critical_is_no_silent_error():
    read = read_document("authorization", [1], {"payer": "Northfield Health"})
    answer = AnswerDocument(kind="authorization", pages=[1], data={"payer": "Southfield Health"})
    counts = score_file(result_of(read), [answer]).by_field()["authorization:payer"]
    assert counts == Counts(wrong=1)


def test_a_reason_that_names_a_field_flags_it():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6189"},
        reasons=[Reason(code="invented", field="member.id", reason="invented", critical=True)],
    )
    answer = AnswerDocument(kind="authorization", pages=[1], data={"member": {"id": "W1234S6789"}})
    counts = score_file(result_of(read), [answer]).by_field()["authorization:member.id"]
    assert counts == Counts(wrong=1, flagged=1)


def test_a_reason_on_a_list_flags_every_field_of_every_item():
    read = read_document(
        "authorization",
        [1],
        {"services.1.code": "97154", "services.2.unit": "days"},
        reasons=[Reason(code="invented", field="services", reason="invented", critical=True)],
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"services": [{"code": "97153"}, {"unit": "hours"}]},
    )
    by_field = score_file(result_of(read), [answer]).by_field()
    assert by_field["authorization:services.code"] == Counts(wrong=1, flagged=1)
    assert by_field["authorization:services.unit"] == Counts(wrong=1, flagged=1)


def test_a_reason_with_no_field_sends_every_field_of_its_document_to_a_person():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6189"},
        reasons=[Reason(code="invented", reason="invented", critical=True)],
    )
    answer = AnswerDocument(kind="authorization", pages=[1], data={"member": {"id": "W1234S6789"}})
    counts = score_file(result_of(read), [answer]).by_field()["authorization:member.id"]
    assert counts == Counts(wrong=1, flagged=1)


def test_a_wrong_value_the_reads_disagreed_on_was_caught_by_a_verifying_read():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6189", "member.name": "Maya Ortis", "services.1.code": "97154"},
        reasons=[
            READS_DISAGREE.about("member.id", critical=True),
            ITEM_COUNTS_DIFFER.about("services", critical=True),
            Reason(code="invented", field="member.name", reason="invented", critical=True),
        ],
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"member": {"id": "W1234S6789", "name": "Maya Ortiz"}, "services": []},
    )
    report = score_file(result_of(read), [answer])
    # member.id disagreed and the made-up service code sat in a list whose counts differed;
    # member.name was flagged for another reason, so no verifying read caught it.
    assert report.caught_by_verifiers() == 2
    assert report.flagged_right() == 0


def test_a_verifying_read_is_known_by_its_reasons_code_not_its_sentence():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6189", "member.name": "Maya Ortis"},
        reasons=[
            Reason(code="reads_disagree", field="member.id", reason="invented", critical=True),
            Reason(code="invented", field="member.name", reason=READS_DISAGREE.text, critical=True),
        ],
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"member": {"id": "W1234S6789", "name": "Maya Ortiz"}},
    )
    assert score_file(result_of(read), [answer]).caught_by_verifiers() == 1


def test_a_right_value_the_reader_flagged_is_counted():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6789", "payer": "Northfield Health Plan"},
        reasons=[MODEL_UNSURE.about("member.id", critical=True)],
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"member": {"id": "W1234S6789"}, "payer": "Northfield Health Plan"},
    )
    report = score_file(result_of(read), [answer])
    assert (report.flagged_right(), report.caught_by_verifiers()) == (1, 0)


def test_the_printed_report_says_what_the_safeguards_caught_and_cost():
    caught = [line("member.id", "wrong", reasons=["reads_disagree"])] * 3
    costly = [line("member.name", "right", reasons=["model_unsure"])] * 4
    text = ScoreReport(fields=caught + costly).as_text()
    assert "caught by a verifying read: 3" in text
    assert "right but flagged: 4" in text


def test_a_pair_of_different_kinds_is_counted_and_its_values_are_made_up():
    read = read_document("referral", [1], {"service_requested": "ABA therapy"})
    report = score_file(
        file_result([read], pages=1, usage=Usage()),
        [AnswerDocument(kind="authorization", pages=[1], data={})],
    )
    assert report.wrong_kind == 1
    assert report.by_field() == {"referral:service_requested": Counts(made_up=1, silent_errors=1)}


def test_documents_read_and_flagged_are_counted():
    flagged = read_document(
        "authorization",
        [1],
        {"payer": "Northfield"},
        reasons=[Reason(code="invented", reason="invented")],
    )
    clean = Document(confidence="unread", kind="cover_sheet", pages=[2])
    report = score_file(result_of(flagged, clean), [])
    assert (report.documents_read, report.documents_flagged) == (2, 1)


def test_reports_add_up():
    payer_right = line("payer", "right", critical=False)
    decision_wrong = line("decision", "wrong", reasons=["reads_disagree"])
    payer_made_up = line("payer", "made_up", critical=False)
    one = ScoreReport(
        files=1,
        documents_matched=2,
        documents_read=3,
        documents_in_answers=2,
        documents_flagged=1,
        no_answers=1,
        drafts_waiting=1,
        files_failed=1,
        fields=[payer_right, decision_wrong],
        usage=Usage(requests=2, input_tokens=200, output_tokens=20),
    )
    two = ScoreReport(
        files=1,
        documents_extra=1,
        documents_missed=1,
        wrong_kind=1,
        documents_read=1,
        documents_in_answers=1,
        no_answers=1,
        drafts_waiting=1,
        files_failed=2,
        fields=[payer_made_up],
        usage=Usage(requests=1, input_tokens=100, output_tokens=10),
    )
    total = one + two
    assert total == ScoreReport(
        files=2,
        documents_matched=2,
        documents_extra=1,
        documents_missed=1,
        wrong_kind=1,
        documents_read=4,
        documents_in_answers=3,
        documents_flagged=1,
        no_answers=2,
        drafts_waiting=2,
        files_failed=3,
        fields=[payer_right, decision_wrong, payer_made_up],
        usage=Usage(requests=3, input_tokens=300, output_tokens=30),
    )
    # Every tally comes from the lines, so it adds up with them.
    assert total.by_field() == {
        "authorization:payer": Counts(right=1, made_up=1),
        "authorization:decision": Counts(wrong=1, flagged=1),
    }
    assert total.caught_by_verifiers() == 1


def test_the_printed_report_holds_no_value():
    read = read_document("authorization", [1], {"member.name": "Maya Ortiz"})
    text = score_file(
        file_result([read], pages=1, usage=Usage()),
        [AnswerDocument(kind="authorization", pages=[1], data={"member": {"name": "Maya Ortis"}})],
    ).as_text()
    assert "Maya" not in text and "Ortis" not in text and "authorization:member.name" in text


def test_the_printed_report_shows_counts_share_and_tokens_but_no_price():
    report = ScoreReport(
        files=2,
        documents_matched=3,
        documents_read=4,
        documents_flagged=1,
        no_answers=1,
        fields=[line("member.id", "wrong")],
        usage=Usage(requests=5, input_tokens=5000, output_tokens=500),
    )
    text = report.as_text()
    assert "no answers: 1" in text
    assert "1 of 4 documents (25%)" in text
    assert "silent errors: 1" in text
    assert "5000 input tokens" in text and "500 output tokens" in text
    assert "$" not in text and "cost" not in text.lower()


def test_an_empty_report_prints():
    assert "0 of 0 documents" in ScoreReport().as_text()


def test_load_answers_reads_an_answer_file(tmp_path):
    path = tmp_path / "fax.answers.json"
    path.write_text(
        json.dumps({"documents": [{"kind": "cover_sheet", "pages": [1], "data": None}]})
    )
    (answer,) = load_answers(path)
    assert (answer.kind, answer.pages, answer.data, answer.unsure) == (
        GENERAL.kind("cover_sheet"),
        [1],
        None,
        [],
    )


@pytest.mark.parametrize(
    "content",
    [
        '{"documents": [{"kind": "authorization", "pages": [1], "data": {"payer": "Juniper',
        '{"documents": [{"kind": "authorization", "pages": "Juniper Lane", "data": null}]}',
        '{"documents": [{"kind": "Juniper Lane", "pages": [1], "data": null}]}',
        (
            '{"documents": [{"kind": "authorization", "pages": [1], '
            '"data": {"notice_date": "Juniper Lane"}}]}'
        ),
        '{"documents": [{"kind": "cover_sheet", "pages": [1], "data": {"x": "Juniper Lane"}}]}',
        '{"Juniper Lane": []}',
        b"\xff\xfeJuniper Lane",
        b'{"documents": "Juniper \xff Lane"}',
    ],
    ids=[
        "not json",
        "bad pages",
        "unknown kind",
        "bad value",
        "data for no model",
        "no documents",
        "not text",
        "not utf-8",
    ],
)
def test_a_bad_answer_file_raises_an_error_that_names_only_its_path(tmp_path, content):
    path = tmp_path / "fax.answers.json"
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)
    with pytest.raises(MedstructError) as raised:
        load_answers(path)
    assert str(path) in str(raised.value)
    assert "Juniper" not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__context__ is None


def test_answers_from_writes_every_field_of_each_document():
    read = read_document("authorization", [1, 2], {"payer": "Northfield Health Plan"})
    answers = answers_from(
        result_of(read, Document(confidence="unread", kind="cover_sheet", pages=[3]))
    )
    authorization, cover = answers["documents"]
    assert authorization["kind"] == "authorization" and authorization["pages"] == [1, 2]
    assert authorization["data"]["payer"] == "Northfield Health Plan"
    assert authorization["data"]["notice_date"] is None
    assert authorization["data"]["services"] == []
    assert cover == {"kind": "cover_sheet", "pages": [3], "data": None}


def test_draft_writes_a_draft_beside_the_file_that_only_its_owner_can_read(tmp_path):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    model = ScriptedModel([sorted_as("other")])
    report = score_folder(Reader(model), tmp_path, draft=True)
    draft = tmp_path / "fax.draft.json"
    assert json.loads(draft.read_text()) == {
        "documents": [{"kind": "other", "pages": [1], "data": None}]
    }
    assert draft.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "fax.answers.json").exists()
    assert (report.files, report.no_answers, report.drafts_waiting) == (0, 1, 1)


def test_a_draft_is_never_scored(tmp_path):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.draft.json").write_text(
        json.dumps({"documents": [{"kind": "other", "pages": [1], "data": None}]})
    )
    model = ScriptedModel([])
    report = score_folder(Reader(model), tmp_path)
    assert model.calls == []
    assert (report.files, report.no_answers, report.drafts_waiting) == (0, 1, 1)


def test_with_draft_a_file_that_has_a_draft_is_not_read_again(tmp_path):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.draft.json").write_text("{}")
    model = ScriptedModel([])
    report = score_folder(Reader(model), tmp_path, draft=True)
    assert model.calls == []
    assert (tmp_path / "fax.draft.json").read_text() == "{}"
    assert (report.no_answers, report.drafts_waiting) == (1, 1)


def test_the_printed_report_says_how_many_drafts_wait():
    assert "drafts waiting: 2" in ScoreReport(no_answers=2, drafts_waiting=2).as_text()


def sorted_as(kind_name):
    return {
        "pages": [
            {
                "page": 1,
                "turn": 0,
                "blank": False,
                "parts": [{"kind": kind_name, "starts_document": True, "title": "", "summary": ""}],
            }
        ]
    }


def test_a_file_with_no_answer_file_is_skipped_and_counted(tmp_path):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    model = ScriptedModel([])
    report = score_folder(Reader(model), tmp_path)
    assert model.calls == []
    assert (report.files, report.no_answers) == (0, 1)
    assert not (tmp_path / "fax.answers.json").exists()


def test_score_folder_scores_each_file_in_sorted_order(tmp_path):
    for name, kind_name in (("b", "junk"), ("a", "cover_sheet")):
        (tmp_path / f"{name}.pdf").write_bytes(make_pdf([(425, 550)]))
        (tmp_path / f"{name}.answers.json").write_text(
            json.dumps({"documents": [{"kind": "cover_sheet", "pages": [1], "data": None}]})
        )
    # The first answer goes to a.pdf: a cover sheet, which matches; b.pdf is read as junk.
    model = ScriptedModel([sorted_as("cover_sheet"), sorted_as("junk")])
    report = score_folder(Reader(model), tmp_path)
    assert (report.files, report.documents_matched, report.wrong_kind) == (2, 1, 1)
    assert report.usage == Usage(requests=2, input_tokens=200, output_tokens=20)


def test_a_file_to_read_is_a_pdf_or_an_image_whose_suffix_is_known_in_any_case(tmp_path):
    files = {
        "B.PDF": make_pdf([(425, 550)]),
        "a.pdf": make_pdf([(425, 550)]),
        "c.Pdf": make_pdf([(425, 550)]),
        "d.png": make_image("PNG"),
        "e.JPG": make_image("JPEG"),
        "f.jpeg": make_image("JPEG"),
        "g.tif": make_image("TIFF"),
        "h.TIFF": make_image("TIFF"),
        "i.gif": make_image("GIF"),
        "j.bmp": make_image("BMP"),
        "k.webp": make_image("WEBP"),
    }
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
        (tmp_path / f"{name.split('.')[0]}.answers.json").write_text(COVER_ANSWERS)
    (tmp_path / "notes.txt").write_text("invented")
    (tmp_path / "scan.svg").write_text("<svg/>")
    # In sorted order B.PDF comes first; only it is read as a cover sheet.
    model = ScriptedModel([sorted_as("cover_sheet")] + [sorted_as("junk")] * 10)
    report = score_folder(Reader(model), tmp_path)
    assert (report.files, report.documents_matched, report.wrong_kind) == (11, 1, 10)


def test_the_answer_file_of_an_image_is_named_after_its_stem(tmp_path):
    (tmp_path / "scan.png").write_bytes(make_image("PNG"))
    (tmp_path / "scan.answers.json").write_text(COVER_ANSWERS)
    report = score_folder(Reader(ScriptedModel([sorted_as("cover_sheet")])), tmp_path)
    assert (report.files, report.documents_matched) == (1, 1)


def test_with_draft_an_image_gets_a_draft_named_after_its_stem(tmp_path):
    (tmp_path / "scan.jpg").write_bytes(make_image("JPEG"))
    score_folder(Reader(ScriptedModel([sorted_as("other")])), tmp_path, draft=True)
    assert (tmp_path / "scan.draft.json").exists()


def test_a_folder_with_no_file_is_an_error(tmp_path):
    (tmp_path / "notes.txt").write_text("invented")
    with pytest.raises(MedstructError) as raised:
        score_folder(Reader(ScriptedModel([])), tmp_path)
    assert str(raised.value) == (
        "the folder holds no file to read: no file ends in "
        ".pdf, .png, .jpg, .jpeg, .tif, .tiff, .gif, .bmp or .webp"
    )


COVER_ANSWERS = json.dumps({"documents": [{"kind": "cover_sheet", "pages": [1], "data": None}]})


def test_every_answer_file_is_checked_before_any_file_is_read(tmp_path):
    for name in ("a", "b"):
        (tmp_path / f"{name}.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "a.answers.json").write_text(COVER_ANSWERS)
    (tmp_path / "b.answers.json").write_text('{"documents": "Juniper Lane"}')
    model = ScriptedModel([])
    with pytest.raises(MedstructError) as raised:
        score_folder(Reader(model), tmp_path)
    assert model.calls == []
    assert str(tmp_path / "b.answers.json") in str(raised.value)
    assert "Juniper" not in str(raised.value)


def test_a_file_that_fails_is_counted_and_handed_to_on_failure_and_the_run_goes_on(
    tmp_path, capsys
):
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.answers.json").write_text(COVER_ANSWERS)
    (tmp_path / "a.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "b.pdf").write_bytes(b"not a pdf")
    (tmp_path / "c.pdf").write_bytes(make_pdf([(425, 550)]))
    model = ScriptedModel([ModelError("invented failure"), sorted_as("cover_sheet")])
    failures = []
    report = score_folder(
        Reader(model), tmp_path, on_failure=lambda path, error: failures.append((path, str(error)))
    )
    assert (report.files, report.files_failed, report.documents_matched) == (1, 2, 1)
    assert failures == [
        (tmp_path / "a.pdf", "invented failure"),
        (
            tmp_path / "b.pdf",
            (
                "the file is neither a PDF nor an image in one of these formats: "
                "PNG, JPEG, TIFF, GIF, BMP, WebP"
            ),
        ),
    ]
    assert capsys.readouterr() == ("", "")


def test_without_on_failure_a_failed_file_is_only_counted(tmp_path, capsys):
    (tmp_path / "a.answers.json").write_text(COVER_ANSWERS)
    (tmp_path / "a.pdf").write_bytes(b"not a pdf")
    report = score_folder(Reader(ScriptedModel([])), tmp_path)
    assert report.files_failed == 1
    assert capsys.readouterr() == ("", "")


def test_file_names_that_differ_only_in_case_are_refused_before_any_read(monkeypatch, tmp_path):
    # Most Macs cannot hold both names in one folder, so the listing is invented.
    names = [tmp_path / "a.pdf", tmp_path / "A.PDF", tmp_path / "b.pdf"]
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(names))
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    model = ScriptedModel([])
    with pytest.raises(MedstructError) as raised:
        score_folder(Reader(model), tmp_path)
    assert model.calls == []
    assert str(raised.value) == (
        f"{tmp_path / 'A.PDF'} and {tmp_path / 'a.pdf'} have one stem, "
        "so they would share one answer file and one draft"
    )


def test_two_files_with_one_stem_are_refused_before_any_read(tmp_path):
    (tmp_path / "scan.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "Scan.png").write_bytes(make_image("PNG"))
    model = ScriptedModel([])
    with pytest.raises(MedstructError) as raised:
        score_folder(Reader(model), tmp_path)
    assert model.calls == []
    assert str(raised.value) == (
        f"{tmp_path / 'Scan.png'} and {tmp_path / 'scan.pdf'} have one stem, "
        "so they would share one answer file and one draft"
    )


def test_a_draft_that_fails_while_being_written_is_removed(monkeypatch, tmp_path):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    real_fdopen = os.fdopen

    class FullDisk:
        def __init__(self, handle, mode):
            self.file = real_fdopen(handle, mode)

        def __enter__(self):
            return self

        def __exit__(self, *stopped):
            self.file.close()

        def write(self, text):
            self.file.write(text[:10])
            self.file.flush()
            raise OSError(28, "invented: no space left")

    monkeypatch.setattr(os, "fdopen", FullDisk)
    with pytest.raises(MedstructError, match="fax.draft.json cannot be written"):
        score_folder(Reader(ScriptedModel([sorted_as("other")])), tmp_path, draft=True)
    assert not (tmp_path / "fax.draft.json").exists()


def test_the_printed_report_says_how_many_files_failed():
    assert "1 scored, 2 failed" in ScoreReport(files=1, files_failed=2).as_text()


SAMPLES = sorted((Path(__file__).parent.parent / "samples" / "invented").glob("*.answers.json"))


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name.split(".")[0])
def test_an_invented_answer_file_scored_against_itself_is_all_right(path):
    answers = load_answers(path)
    documents = [
        Document(
            kind=answer.kind.name,
            pages=answer.pages,
            data=answer.data,
            confidence="unread" if answer.data is None else "single",
        )
        for answer in answers
    ]
    report = medstruct.score.score_file(result_of(*documents), answers, specialty=GENERAL)
    assert report.documents_matched == len(answers)
    total = sum(report.by_field().values(), Counts())
    assert total == Counts(right=total.right)


def test_a_tie_in_shared_pages_pairs_documents_of_the_same_kind():
    read = read_document("referral", [1], {"service_requested": "ABA therapy"})
    result = result_of(Document(confidence="unread", kind="cover_sheet", pages=[1]), read)
    answers = [
        AnswerDocument(kind="referral", pages=[1], data={"service_requested": "ABA therapy"}),
        AnswerDocument(kind="cover_sheet", pages=[1], data=None),
    ]
    report = score_file(result, answers)
    assert (report.documents_matched, report.wrong_kind) == (2, 0)
    assert report.by_field()["referral:service_requested"] == Counts(right=1)


def test_an_answer_with_no_data_is_matched_and_scores_no_field():
    read = read_document("authorization", [1], {"member.id": "W1234S6789"})
    report = score_file(
        result_of(read), [AnswerDocument(kind="authorization", pages=[1], data=None)]
    )
    assert report.documents_matched == 1 and report.by_field() == {}


def test_a_hand_built_answer_that_does_not_fit_raises_a_library_error():
    answer = AnswerDocument(kind="authorization", pages=[1], data={"notice_date": "Juniper Lane"})
    with pytest.raises(MedstructError) as raised:
        check_answers([read_answer(), answer], specialty=GENERAL)
    assert str(raised.value) == (
        "an answer has something that does not fit the format at documents.2.data.notice_date"
    )
    assert raised.value.__cause__ is None and raised.value.__context__ is None


def test_an_answer_is_checked_once_and_keeps_its_data_built_in_its_kinds_model():
    (answer,) = check_answers([read_answer()], specialty=GENERAL)
    authorization = GENERAL.kind("authorization")
    assert answer.kind is authorization and isinstance(answer.data, authorization.model)
    assert answer.data.member.id == "W1234S6789"
    # Its data is patient data in a real answer file, so printing one shows none of it.
    assert "W1234S6789" not in repr(answer) and "authorization" in repr(answer)


@pytest.mark.parametrize(
    ("data", "location"),
    [
        ({"member": {"Juniper Lane": "Maya"}}, "documents.1.data.member"),
        ({"Juniper Lane": "Maya"}, "documents.1.data"),
        ({"id": "Juniper Lane"}, "documents.1.data"),
        ({"services": [{}, {"Juniper Lane": "x"}]}, "documents.1.data.services.2"),
        ({"notice_date": "Juniper Lane"}, "documents.1.data.notice_date"),
        ({"total": {"quantity": "Juniper Lane"}}, "documents.1.data.total.quantity"),
    ],
    ids=["nested key", "top key", "known name misplaced", "list item key", "date", "number"],
)
def test_a_bad_answer_file_names_where_the_trouble_is_but_no_key_or_value(tmp_path, data, location):
    path = tmp_path / "fax.answers.json"
    path.write_text(
        json.dumps({"documents": [{"kind": "authorization", "pages": [1], "data": data}]})
    )
    with pytest.raises(MedstructError) as raised:
        load_answers(path)
    message = str(raised.value)
    assert message.endswith(f" {location}")
    assert "Juniper" not in message and "Maya" not in message
    assert raised.value.__cause__ is None and raised.value.__context__ is None


def test_an_answer_file_that_cannot_be_read_raises_a_library_error(tmp_path):
    path = tmp_path / "fax.answers.json"
    path.mkdir()
    with pytest.raises(MedstructError) as raised:
        load_answers(path)
    assert str(path) in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__context__ is None


def test_a_draft_that_cannot_be_written_raises_a_library_error(tmp_path):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.draft.json").symlink_to(tmp_path / "missing" / "fax.draft.json")
    model = ScriptedModel([sorted_as("cover_sheet")])
    with pytest.raises(MedstructError) as raised:
        score_folder(Reader(model), tmp_path, draft=True)
    assert "fax.draft.json" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__context__ is None


def test_an_answer_document_refuses_a_key_it_does_not_have(tmp_path):
    with pytest.raises(ValidationError) as caught:
        AnswerDocument.model_validate(
            {"kind": "cover_sheet", "pages": [1], "data": None, "Juniper Lane": "Maya"}
        )
    assert [error["type"] for error in caught.value.errors()] == ["extra_forbidden"]
    path = tmp_path / "fax.answers.json"
    path.write_text(
        json.dumps(
            {"documents": [{"kind": "cover_sheet", "pages": [1], "data": None, "Juniper": 1}]}
        )
    )
    with pytest.raises(MedstructError) as raised:
        load_answers(path)
    assert str(raised.value).endswith("has a key that is not in the format in documents.1")
    assert "Juniper" not in str(raised.value)


def test_an_answer_documents_repr_hides_its_data():
    answer = AnswerDocument(kind="authorization", pages=[1], data={"payer": "Juniper Lane"})
    assert "Juniper" not in repr(answer) and "Juniper" not in str(answer)
    assert "Juniper" not in repr(list(answer.__repr_args__()))


def test_a_read_kind_the_specialty_lacks_is_the_librarys_error():
    memo = Document(confidence="unread", kind="memo", pages=[1])
    other = GENERAL.kind("other")
    clinic = Specialty("clinic", "an invented clinic", (Kind("memo", "an invented memo."), other))
    answers = check_answers([AnswerDocument(kind="memo", pages=[1], data=None)], specialty=clinic)
    assert medstruct.score.score_file(result_of(memo), answers, specialty=clinic).wrong_kind == 0
    with pytest.raises(MedstructError, match="memo.*general") as caught:
        score_file(result_of(memo), [])
    assert caught.value.__context__ is None


def test_a_field_the_answers_mark_unsure_is_not_scored_and_is_counted():
    read = read_document("authorization", [1], {"member.id": "W1234S6189", "payer": "Northfield"})
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"member": {"id": "W1234S6789"}, "payer": "Northfield"},
        unsure=["member.id"],
    )
    report = score_file(result_of(read), [answer])
    assert "authorization:member.id" not in report.by_field()
    assert report.by_field()["authorization:payer"] == Counts(right=1)
    assert report.not_scored() == 1


def test_an_unsure_list_item_leaves_out_that_item_alone():
    read = read_document(
        "authorization", [1], {"services.1.code": "97153", "services.2.code": "97154"}
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"services": [{"code": "97153"}, {"code": "97155"}]},
        unsure=["services.2.code"],
    )
    report = score_file(result_of(read), [answer])
    assert report.by_field()["authorization:services.code"] == Counts(right=1)
    assert report.not_scored() == 1


def test_an_unsure_list_leaves_out_every_field_of_every_item():
    read = read_document(
        "authorization",
        [1],
        {"services.1.code": "97154", "services.2.unit": "days", "payer": "Northfield"},
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"services": [{"code": "97153"}, {"unit": "hours"}], "payer": "Northfield"},
        unsure=["services"],
    )
    report = score_file(result_of(read), [answer])
    assert set(report.by_field()) == {"authorization:payer"}
    assert report.not_scored() == 2


def test_the_printed_report_says_how_many_fields_were_left_out():
    text = ScoreReport(fields=[line("payer", "not_scored")] * 3).as_text()
    assert "left out of the count: 3 fields the answers mark unsure" in text


@pytest.mark.parametrize(
    ("kind_name", "unsure", "location"),
    [
        ("authorization", ["payer", "Juniper Lane"], "documents.1.unsure.2"),
        ("authorization", ["services.0.code"], "documents.1.unsure.1"),
        ("authorization", ["services.Juniper.code"], "documents.1.unsure.1"),
        ("authorization", ["services.2"], "documents.1.unsure.1"),
        ("authorization", ["services.code"], "documents.1.unsure.1"),
        ("authorization", ["member"], "documents.1.unsure.1"),
        ("authorization", ["member.id.1"], "documents.1.unsure.1"),
        ("authorization", ["services.2.Juniper"], "documents.1.unsure.1"),
        ("cover_sheet", ["payer"], "documents.1.unsure.1"),
        ("authorization", ["services.02.code"], "documents.1.unsure.1"),
        ("authorization", ["services.\u00b2.code"], "documents.1.unsure.1"),
        ("authorization", ["services.\u00b2\u200b.code"], "documents.1.unsure.1"),
        ("authorization", ["services.\u0661.code"], "documents.1.unsure.1"),
        ("authorization", ["services.3.code"], "documents.1.unsure.1"),
    ],
    ids=[
        "unknown name",
        "item zero",
        "item not a number",
        "item alone",
        "list field without item",
        "object not list",
        "number after a plain field",
        "unknown field of an item",
        "kind with no format",
        "leading zero",
        "superscript two",
        "superscript two and a zero-width space",
        "arabic-indic one",
        "beyond the answer's list",
    ],
)
def test_an_unsure_name_that_is_no_field_of_the_kind_is_an_answer_file_error(
    tmp_path, kind_name, unsure, location
):
    path = tmp_path / "fax.answers.json"
    # The answer's own list holds two services, so services.3 is beyond it.
    data = None if kind_name == "cover_sheet" else {"services": [{}, {}]}
    path.write_text(
        json.dumps(
            {"documents": [{"kind": kind_name, "pages": [1], "data": data, "unsure": unsure}]}
        )
    )
    with pytest.raises(MedstructError) as raised:
        load_answers(path)
    message = str(raised.value)
    assert message == f"{path} names in unsure no field of its kind at {location}"
    assert "Juniper" not in message
    assert raised.value.__cause__ is None and raised.value.__context__ is None


def test_an_unsure_name_that_is_no_field_is_found_before_any_file_is_read(tmp_path):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text(
        json.dumps(
            {"documents": [{"kind": "referral", "pages": [1], "data": {}, "unsure": ["nope"]}]}
        )
    )
    model = ScriptedModel([])
    with pytest.raises(MedstructError, match="names in unsure no field"):
        score_folder(Reader(model), tmp_path)
    assert model.calls == []


def test_a_hand_built_answer_with_an_unsure_name_that_is_no_field_is_refused():
    read = read_document("authorization", [1], {"member.id": "W1234S6789"})
    answer = AnswerDocument(kind="authorization", pages=[1], data={}, unsure=["Juniper Lane"])
    with pytest.raises(MedstructError) as raised:
        score_file(result_of(read), [answer])
    assert "Juniper" not in str(raised.value)


def scored(*documents, answers):
    return score_file(result_of(*documents), answers)


def test_unflagged_critical_fields_are_counted_with_the_bound_on_their_error_rate():
    read = read_document(
        "authorization",
        [1],
        {
            "member.id": "W1234S6789",
            "member.name": "Maya Ortis",
            "decision": "approved",
            "payer": "Northfield",
        },
        reasons=[Reason(code="invented", field="decision", reason="invented", critical=True)],
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={
            "member": {"id": "W1234S6789", "name": "Maya Ortiz"},
            "decision": "denied",
            "notice_date": "2026-11-02",
            "authorized_period": {"start": "2026-11-01"},
        },
    )
    report = scored(read, answers=[answer])
    # No reason points at member.id, member.name or authorized_period.start: the name is
    # wrong and the start was left out, so two of the three are wrong. decision is named by
    # a reason. payer and notice_date are not critical.
    assert report.unflagged_critical() == Tally(total=3, wrong=2)
    assert report.silent_errors() == {"wrong": 1, "made_up": 0, "missed": 1}
    assert report.unflagged_critical().bound == upper_bound(2, 3)
    assert report.critical_flagged() == 1


def test_values_given_are_counted_by_their_confidence():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6789", "member.name": "Maya Ortis", "payer": "Northfield"},
        reasons=[MODEL_UNSURE.about("member.name", critical=True)],
    )
    read.fields["member.id"] = read.fields["member.id"].model_copy(
        update={"confidence": "confirmed"}
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"member": {"id": "W1234S6789", "name": "Maya Ortiz"}, "payer": "Southfield"},
    )
    by_confidence = scored(read, answers=[answer]).by_confidence()
    assert by_confidence == {
        "confirmed": Tally(total=1, wrong=0),
        "single": Tally(total=1, wrong=1),
        "doubtful": Tally(total=1, wrong=1),
    }


def test_each_reason_counts_the_scored_fields_it_named_and_how_many_were_wrong():
    read = read_document(
        "authorization",
        [1],
        {
            "member.id": "W1234S6789",
            "member.name": "Maya Ortis",
            "services.1.code": "97153",
            "services.2.code": "97154",
        },
        reasons=[
            READS_DISAGREE.about("member.id", critical=True),
            READS_DISAGREE.about("member.name", critical=True),
            READS_DISAGREE.about("member.name", critical=True),
            ITEM_COUNTS_DIFFER.about("services", critical=True),
            Reason(code="invented", reason="invented"),
        ],
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={
            "member": {"id": "W1234S6789", "name": "Maya Ortiz"},
            "services": [{"code": "97153"}, {"code": "97155"}],
        },
        unsure=["services.2.code"],
    )
    assert scored(read, answers=[answer]).by_reason() == {
        "item_counts_differ": Tally(total=1, wrong=0),
        "reads_disagree": Tally(total=2, wrong=1),
    }


def test_a_value_no_read_could_make_out_is_missed_and_a_reason_points_at_it():
    read = read_document("authorization", [1], {})
    read.fields["member.id"] = FieldInfo(page=1, confidence="illegible")
    read.needs_review = [CANNOT_BE_READ.about("member.id", critical=True)]
    answer = AnswerDocument(kind="authorization", pages=[1], data={"member": {"id": "W1234S6789"}})
    report = scored(read, answers=[answer])
    assert report.by_reason() == {"cannot_be_read": Tally(total=1, wrong=1)}
    # One value not given, and a reason points at it.
    assert report.not_given() == (1, 1)
    assert (report.critical_flagged(), report.unflagged_critical()) == (1, Tally(0, 0))


def test_the_documents_found_held_by_the_answers_and_paired_are_counted():
    read = read_document("referral", [1], {"service_requested": "ABA therapy"})
    answers = [
        AnswerDocument(kind="referral", pages=[1], data=None),
        AnswerDocument(kind="cover_sheet", pages=[2], data=None),
    ]
    report = scored(read, answers=answers)
    assert (report.documents_read, report.documents_in_answers, report.documents_matched) == (
        1,
        2,
        1,
    )
    assert (report.documents_extra, report.documents_missed) == (0, 1)
    assert "documents: 1 found, 2 in the answers, 1 matched, 0 wrong kind, 0 extra, 1 missed" in (
        report.as_text()
    )


def step(number, action, model, input_tokens, output_tokens):
    return Step(
        id=number,
        action=action,
        model=model,
        document=None if action == "sort" else 1,
        pages=[1],
        outcome="answered",
        decline_category=None,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        started=0.0,
        seconds=1.0,
        request_id=None,
    )


def test_requests_and_tokens_are_counted_by_action_and_model():
    result = file_result([]).model_copy(
        update={
            "steps": [
                step(1, "sort", "invented-small", 100, 10),
                step(2, "read", "invented-large", 1000, 100),
                step(3, "verify", "invented-large", 500, 50),
                step(4, "verify", "invented-small", 400, 40),
                step(5, "verify", "invented-small", 300, 30),
            ]
        }
    )
    report = score_file(result, [])
    assert report.by_action == {
        "sort": {"invented-small": Usage(requests=1, input_tokens=100, output_tokens=10)},
        "read": {"invented-large": Usage(requests=1, input_tokens=1000, output_tokens=100)},
        "verify": {
            "invented-large": Usage(requests=1, input_tokens=500, output_tokens=50),
            "invented-small": Usage(requests=2, input_tokens=700, output_tokens=70),
        },
    }
    twice = report + report
    assert twice.by_action["verify"]["invented-small"] == Usage(
        requests=4, input_tokens=1400, output_tokens=140
    )
    rows = [line.split() for line in report.as_text().splitlines()]
    assert ["action", "model", "requests", "input_tokens", "output_tokens"] in rows
    assert ["verify", "invented-small", "2", "700", "70"] in rows


def test_each_field_compared_or_left_out_has_one_outcome_with_its_places_and_codes():
    read = read_document(
        "authorization",
        [2],
        {"member.id": "W1234S6789", "member.name": "Maya Ortis", "payer": "Northfield"},
        reasons=[READS_DISAGREE.about("member.name", critical=True)],
    )
    answers = [
        AnswerDocument(kind="cover_sheet", pages=[1], data=None),
        AnswerDocument(
            kind="authorization",
            pages=[2],
            data={
                "member": {"id": "W1234S6789", "name": "Maya Ortiz"},
                "notice_date": "2026-11-02",
            },
            unsure=["payer"],
        ),
    ]
    report = score_file(result_of(read), answers, file=3)
    outcomes = {line.field: line for line in report.fields}
    assert outcomes["member.name"] == FieldOutcome(
        file=3,
        document=2,
        kind="authorization",
        field="member.name",
        critical=True,
        outcome="wrong",
        confidence="doubtful",
        reasons=["reads_disagree"],
        pages=[2],
    )
    assert (outcomes["member.id"].outcome, outcomes["member.id"].reasons) == ("right", [])
    assert (outcomes["notice_date"].outcome, outcomes["notice_date"].confidence) == (
        "missed",
        None,
    )
    assert (outcomes["payer"].outcome, outcomes["payer"].critical) == ("not_scored", False)


def test_the_printed_report_states_the_bound_and_the_breakdowns():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6789", "member.name": "Maya Ortis"},
        reasons=[READS_DISAGREE.about("member.name", critical=True)],
    )
    answer = AnswerDocument(
        kind="authorization", pages=[1], data={"member": {"id": "W1234S6789", "name": "Maya Ortiz"}}
    )
    text = scored(read, answers=[answer]).as_text()
    rows = [line.split() for line in text.splitlines()]
    bound = 100 * upper_bound(0, 1)
    assert "unflagged critical fields: 1, 0 wrong: 0 wrong values, 0 made up, 0 missed" in text
    assert f"at most {bound:.2f}% of unflagged critical fields are wrong, with 95% confidence" in (
        text
    )
    assert "critical fields a reason points at: 1" in text
    assert ["confidence", "fields", "wrong", "at_most_wrong"] in rows
    assert ["doubtful", "1", "1", "100.00%"] in rows
    assert ["single", "1", "0", f"{bound:.2f}%"] in rows
    assert ["reason", "fields", "wrong"] in rows
    assert ["reads_disagree", "1", "1"] in rows


def test_the_json_report_holds_every_count_and_the_bounds():
    read = read_document("authorization", [1], {"member.id": "W1234S6789"})
    answer = AnswerDocument(kind="authorization", pages=[1], data={"member": {"id": "W1234S6789"}})
    report = scored(read, answers=[answer])
    printed = json.loads(json.dumps(report.as_dict()))
    assert printed["files"] == 1 and printed["documents_in_answers"] == 1
    assert printed["by_field"]["authorization:member.id"]["right"] == 1
    assert printed["confidence_level"] == 0.95 and printed["silent_errors"] == 0
    assert printed["unflagged_critical"] == {
        "fields": 1,
        "wrong": 0,
        "wrong_values": 0,
        "made_up": 0,
        "missed": 0,
        "upper_bound": upper_bound(0, 1),
    }
    assert printed["unflagged_documents"] == {
        "documents": 1,
        "wrong": 0,
        "upper_bound": upper_bound(0, 1),
    }
    assert printed["critical_flagged"] == 0
    assert not any("accepted" in key for key in printed)
    assert printed["by_confidence"]["single"] == {
        "fields": 1,
        "wrong": 0,
        "upper_bound": upper_bound(0, 1),
    }
    assert printed["by_reason"] == {}
    assert printed["not_scored"] == 0
    assert "fields" not in printed


SENTINEL = "QUILLZEBRA"


def sentinel_entry(path, value):
    return {
        "path": path,
        "item": 0,
        "value": value,
        "page": 1,
        "handwritten": False,
        "sure": True,
        "status": "read",
    }


def test_nothing_a_report_prints_holds_a_value_or_a_file_name(tmp_path):
    name = f"{SENTINEL}-file"
    (tmp_path / f"{name}.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / f"{name}.answers.json").write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "kind": "authorization",
                        "pages": [1],
                        "data": {
                            "member": {"id": f"{SENTINEL}1", "name": f"{SENTINEL} Answer"},
                            "payer": f"{SENTINEL} Payer",
                        },
                        "unsure": ["payer"],
                    }
                ]
            }
        )
    )
    model = ScriptedModel(
        {
            "sort": {
                "pages": [
                    {
                        "page": 1,
                        "turn": 0,
                        "blank": False,
                        "parts": [
                            {
                                "kind": "authorization",
                                "starts_document": True,
                                "title": f"{SENTINEL} Title",
                                "summary": f"{SENTINEL} summary",
                            }
                        ],
                    }
                ]
            },
            "read": complete(
                GENERAL.kind("authorization"),
                {
                    "fields": [
                        sentinel_entry("member.id", f"{SENTINEL}1"),
                        sentinel_entry("member.name", f"{SENTINEL} Read"),
                        sentinel_entry("payer", f"{SENTINEL} Other Payer"),
                    ],
                    "groups": [],
                },
            ),
            "verify": complete(
                GENERAL.kind("authorization"),
                {
                    "fields": [
                        sentinel_entry("member.id", f"{SENTINEL}1"),
                        sentinel_entry("member.name", f"{SENTINEL} Verify"),
                    ],
                    "groups": [],
                },
            ),
        }
    )
    report = score_folder(Reader(model), tmp_path)
    assert report.by_reason()["reads_disagree"] == Tally(total=1, wrong=1)
    assert report.not_scored() == 1
    printed = [report.as_text(), json.dumps(report.as_dict()), report.detail()]
    for text in printed:
        assert SENTINEL not in text and SENTINEL.lower() not in text.lower()
    assert len(report.detail().splitlines()) == 3


def test_the_detail_is_one_json_line_per_field_with_the_files_place_in_the_listing(tmp_path):
    for name in ("b", "a", "c"):
        (tmp_path / f"{name}.pdf").write_bytes(make_pdf([(425, 550)]))
    for name in ("a", "c"):
        (tmp_path / f"{name}.answers.json").write_text(
            json.dumps(
                {"documents": [{"kind": "referral", "pages": [1], "data": {"priority": "routine"}}]}
            )
        )
    referral = GENERAL.kind("referral")
    reading = complete(referral, {"fields": [sentinel_entry("priority", "routine")], "groups": []})
    # A verifying read asks for critical fields alone, and priority is not one: it reports
    # each of them blank.
    verifying = complete(referral, {"fields": [], "groups": []})
    model = ScriptedModel({"sort": sorted_as("referral"), "read": reading, "verify": verifying})
    detail = score_folder(Reader(model), tmp_path).detail()
    lines = [json.loads(line) for line in detail.splitlines()]
    assert lines == [
        {
            "file": number,
            "document": 1,
            "kind": "referral",
            "field": "priority",
            "critical": False,
            "outcome": "right",
            "confidence": "single",
            "reasons": [],
            "pages": [1],
            "document_reasons": [],
        }
        for number in (1, 3)
    ]
    assert detail.endswith("\n")


def test_an_unsure_item_number_must_name_an_item_of_the_answers_list(tmp_path):
    path = tmp_path / "fax.answers.json"
    documents = [{"kind": "authorization", "pages": [1], "data": {}, "unsure": ["services.1.code"]}]
    path.write_text(json.dumps({"documents": documents}))
    with pytest.raises(MedstructError, match="names in unsure no field of its kind"):
        load_answers(path)
    documents[0]["data"] = {"services": [{"code": "97153"}]}
    path.write_text(json.dumps({"documents": documents}))
    assert load_answers(path)[0].unsure == ["services.1.code"]


@pytest.mark.parametrize(
    "item", ["\u00b2", "\u00b2QUILLZEBRA", "\u00b2\u200bQUILLZEBRA", "0QUILLZEBRA2"]
)
def test_a_bad_unsure_item_stops_the_command_with_its_place_alone(tmp_path, capsys, item):
    from medstruct.cli import main

    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "kind": "authorization",
                        "pages": [1],
                        "data": {"services": [{"code": "97153"}]},
                        "unsure": [f"services.{item}.code"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert main(["score", str(tmp_path), "--region", "us-east-2"]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err == (
        f"error: {tmp_path / 'fax.answers.json'} names in unsure no field of its kind at "
        "documents.1.unsure.1\n"
    )


def test_values_in_a_document_the_answers_do_not_hold_are_unflagged_and_wrong():
    # Three read authorizations. The first matches its answer. The answer on page 2 is a
    # referral, so the second is of the wrong kind; nothing in the answers is on page 3.
    first = read_document(
        "authorization", [1], {"member.id": "W1234S6789", "member.name": "Maya Ortiz"}
    )
    wrong_kind = read_document(
        "authorization",
        [2],
        {"member.id": "W1234S6789", "member.name": "Maya Ortiz", "decision": "approved"},
    )
    extra = read_document(
        "authorization",
        [3],
        {"member.id": "W1234S6789", "member.name": "Maya Ortiz", "payer": "Northfield"},
        reasons=[MODEL_UNSURE.about("member.name", critical=True)],
    )
    answers = [
        AnswerDocument(
            kind="authorization",
            pages=[1],
            data={"member": {"id": "W1234S6789", "name": "Maya Ortiz"}},
        ),
        AnswerDocument(kind="referral", pages=[2], data=None),
    ]
    report = score_file(result_of(first, wrong_kind, extra), answers)
    # By hand. Critical values given: 2 + 3 + 2 = 7. Unflagged: all but the extra's
    # member.name, which a reason names: 6. Wrong among them: the second's 3 and the
    # extra's member.id: 4, each made up. payer is not critical.
    assert report.unflagged_critical() == Tally(total=6, wrong=4)
    assert report.silent_errors() == {"wrong": 0, "made_up": 4, "missed": 0}
    assert report.critical_flagged() == 1
    # Documents: the first is right; the second is not in the answers where it sits; the
    # third carries a reason; and the answers' referral on page 2 was never found.
    assert report.unflagged_documents() == Tally(total=3, wrong=2)
    assert report.by_field()["authorization:member.id"] == Counts(
        right=1, made_up=2, silent_errors=2
    )
    assert report.by_field()["authorization:member.name"] == Counts(
        right=1, made_up=2, flagged=1, silent_errors=1
    )
    assert report.by_field()["authorization:decision"] == Counts(made_up=1, silent_errors=1)
    assert report.by_field()["authorization:payer"] == Counts(made_up=1)
    assert sum(counts.silent_errors for counts in report.by_field().values()) == 4
    assert report.as_dict()["silent_errors"] == 4
    # Single: 2 right on the first, 3 on the second, member.id and payer on the extra.
    assert report.by_confidence()["single"] == Tally(total=7, wrong=5)
    assert report.by_confidence()["doubtful"] == Tally(total=1, wrong=1)
    unheld = [line for line in report.fields if line.document is None]
    assert len(unheld) == 6 and {line.outcome for line in unheld} == {"made_up"}
    assert (report.wrong_kind, report.documents_extra) == (1, 1)


def test_a_document_paired_with_an_answer_nobody_checked_stays_unscored():
    read = read_document("authorization", [1], {"member.id": "W1234S6789"})
    report = score_file(
        result_of(read), [AnswerDocument(kind="authorization", pages=[1], data=None)]
    )
    assert report.fields == [] and report.unflagged_critical() == Tally(total=0, wrong=0)
    assert report.documents == [] and report.documents_matched == 1


def documents_to_count():
    """Six read authorizations on pages 1 to 6, and answers for all but page 4."""
    member = {"member.id": "W1234S6789", "member.name": "Maya Ortiz"}
    right = {"member": {"id": "W1234S6789", "name": "Maya Ortiz"}}
    reads = [
        read_document("authorization", [1], member),
        read_document("authorization", [2], {**member, "member.name": "Maya Ortis"}),
        read_document(
            "authorization",
            [3],
            {**member, "member.name": "Maya Ortis"},
            reasons=[MODEL_UNSURE.about("member.name", critical=True)],
        ),
        read_document("authorization", [4], member),
        read_document("authorization", [5], member),
        read_document("authorization", [6], {"member.id": "W1234S6789", "payer": "Southfield"}),
    ]
    answers = [
        AnswerDocument(kind="authorization", pages=[1], data=right),
        AnswerDocument(kind="authorization", pages=[2], data=right),
        AnswerDocument(kind="authorization", pages=[3], data=right),
        AnswerDocument(kind="authorization", pages=[5], data=None),
        AnswerDocument(kind="authorization", pages=[6], data={**right, "payer": "Northfield"}),
    ]
    return reads, answers


def test_unflagged_documents_are_counted_with_the_bound_on_their_error_rate():
    reads, answers = documents_to_count()
    report = score_file(file_result(reads, pages=6), answers)
    # By hand. Nobody is asked to look at pages 1, 2, 4 and 6: no reason on the document or
    # its file. Page 3 carries a reason, and nobody checked page 5's answer, so it cannot be
    # judged. Wrong: page 2 (a wrong name), page 4 (the answers hold no such document) and
    # page 6, which left the member's name out. Its wrong payer is not critical.
    assert report.unflagged_documents() == Tally(total=4, wrong=3)
    assert report.unflagged_documents().bound == upper_bound(3, 4)
    outcome = {tuple(document.pages): document for document in report.documents}
    assert set(outcome) == {(1,), (2,), (3,), (4,), (6,)}
    assert (outcome[(3,)].unflagged, outcome[(3,)].wrong) == (False, True)
    assert (outcome[(4,)].document, outcome[(4,)].wrong) == (None, True)
    assert (outcome[(6,)].unflagged, outcome[(6,)].wrong) == (True, True)


def test_the_report_gives_the_bound_on_documents_and_says_what_each_bound_rests_on():
    reads, answers = documents_to_count()
    report = score_file(file_result(reads, pages=6), answers)
    text = " ".join(report.as_text().split())
    bound = f"{100 * upper_bound(3, 4):.2f}%"
    assert "unflagged documents: 4, 3 wrong" in text
    assert f"at most {bound} of unflagged documents are wrong, with 95% confidence" in text
    caveat = (
        "the bound on fields treats each field as its own trial; fields of one document tend "
        "to be right or wrong together, so the true rate may lie above it. the bound on "
        "documents does not rest on that, but it holds only for documents like the ones "
        "scored: files of one sender or one template are alike, so they count for less than "
        "their number and say nothing of a sender or a template that was not scored."
    )
    assert text.count(caveat) == 1
    printed = report.as_dict()
    assert printed["unflagged_documents"] == {
        "documents": 4,
        "wrong": 3,
        "upper_bound": upper_bound(3, 4),
    }
    assert printed["bounds_note"] == caveat
    assert "documents" not in printed or isinstance(printed["documents"], int)


def test_the_values_of_an_answer_no_read_document_matches_are_missed():
    # Page 1: a referral read as an authorization. Page 2: a referral nobody read.
    wrong_kind = read_document("authorization", [1], {"member.id": "W1234S6789"})
    referral = {"service_requested": "ABA therapy", "priority": "routine"}
    answers = [
        AnswerDocument(kind="referral", pages=[1], data=referral, unsure=["priority"]),
        AnswerDocument(kind="referral", pages=[2], data=referral),
        AnswerDocument(kind="cover_sheet", pages=[3], data=None),
    ]
    report = score_file(result_of(wrong_kind), answers)
    # By hand: service_requested is missed twice, priority once (page 1 marks it unsure),
    # and the cover sheet has no data to miss. service_requested is critical and nothing
    # points at it, so each miss is a silent error.
    assert report.by_field()["referral:service_requested"] == Counts(missed=2, silent_errors=2)
    assert report.by_field()["referral:priority"] == Counts(missed=1)
    assert report.not_scored() == 1
    missed = [line for line in report.fields if line.kind == "referral"]
    assert [(line.document, line.pages, line.field, line.outcome) for line in missed] == [
        (1, [1], "priority", "not_scored"),
        (1, [1], "service_requested", "missed"),
        (2, [2], "priority", "missed"),
        (2, [2], "service_requested", "missed"),
    ]
    assert all(line.confidence is None and line.reasons == [] for line in missed)
    # With the made-up member.id of the authorization the answers do not hold.
    assert report.unflagged_critical() == Tally(total=3, wrong=3)
    assert report.silent_errors() == {"wrong": 0, "made_up": 1, "missed": 2}
    # Four documents nobody is asked to look at, all wrong: the authorization that is not in
    # the answers, and the two referrals and the cover sheet that were never found.
    assert report.unflagged_documents() == Tally(total=4, wrong=4)


def test_score_folder_records_the_place_of_each_file_that_failed(tmp_path):
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.answers.json").write_text(COVER_ANSWERS)
        (tmp_path / f"{name}.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "b.pdf").write_bytes(b"not a pdf")
    model = ScriptedModel([sorted_as("cover_sheet"), sorted_as("cover_sheet")])
    report = score_folder(Reader(model), tmp_path)
    assert report.failed_files == [2]


def test_a_failed_files_requests_and_tokens_are_counted_as_far_as_its_read_reported(tmp_path):
    answers = json.dumps({"documents": [{"kind": "authorization", "pages": [1], "data": None}]})
    (tmp_path / "a.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "a.answers.json").write_text(answers)
    failed = ModelError("the model request failed", status=429)
    model = ScriptedModel({"sort": sorted_as("authorization"), "read": failed})
    # One request at a time, so the verifying read behind the failed first read is never sent.
    report = score_folder(Reader(model, max_parallel=1), tmp_path)
    assert (report.files, report.files_failed) == (0, 1)
    # The sort answered, with the scripted model's 100 and 10 tokens; the first read failed,
    # and a request that failed reports no tokens.
    assert report.usage == Usage(requests=2, input_tokens=100, output_tokens=10)
    assert report.by_action == {
        "sort": {"scripted": Usage(requests=1, input_tokens=100, output_tokens=10)},
        "read": {"scripted": Usage(requests=1)},
    }
    assert "usage: at least 2 requests, 100 input tokens, 10 output tokens; 1 failed file" in (
        report.as_text()
    )


def test_the_usage_says_it_is_a_floor_when_a_file_failed():
    usage = Usage(requests=5, input_tokens=5000, output_tokens=500)
    text = ScoreReport(files=1, files_failed=2, usage=usage).as_text()
    assert (
        "usage: at least 5 requests, 5000 input tokens, 500 output tokens; "
        "2 failed files counted as far as known: a request that failed reports no tokens"
    ) in text
    one = ScoreReport(files_failed=1, usage=usage)
    assert "; 1 failed file counted as far as known" in one.as_text()
    assert one.as_dict()["usage_complete"] is False
    complete = ScoreReport(files=1, usage=usage)
    assert "usage: 5 requests, 5000 input tokens, 500 output tokens" in complete.as_text()
    assert "at least" not in complete.as_text()
    assert complete.as_dict()["usage_complete"] is True


def test_one_field_left_out_is_said_in_the_singular():
    assert "left out of the count: 1 field the answers mark unsure" in (
        ScoreReport(fields=[line("payer", "not_scored")]).as_text()
    )


def test_a_draft_shows_the_unsure_slot_for_each_document_with_data():
    read = read_document("authorization", [1], {"payer": "Northfield"})
    documents = answers_from(
        result_of(read, Document(confidence="unread", kind="cover_sheet", pages=[2]))
    )["documents"]
    assert documents[0]["unsure"] == []
    assert "unsure" not in documents[1]


def test_a_reason_without_a_field_leaves_no_field_of_its_document_unflagged():
    # Page 1's only reason is a failed verifying read, which names no field; page 2 has none.
    unverified = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6189", "member.name": "Maya Ortiz"},
        reasons=[VERIFY_FAILED.about()],
    )
    clean = read_document("authorization", [2], {"member.id": "W1234S6789"})
    right = {"member": {"id": "W1234S6789", "name": "Maya Ortiz"}}
    answers = [
        AnswerDocument(kind="authorization", pages=[1], data=right),
        AnswerDocument(kind="authorization", pages=[2], data={"member": {"id": "W1234S6789"}}),
    ]
    report = score_file(file_result([unverified, clean], pages=2), answers)
    # By hand: page 1 gives 2 critical values, both flagged, since its whole document has
    # a reason (one without a field); its wrong member.id goes to a person, so it
    # is flagged, not silent. Page 2 gives 1 critical value, unflagged and right.
    assert report.unflagged_critical() == Tally(total=1, wrong=0)
    assert report.critical_flagged() == 2
    assert report.by_field()["authorization:member.id"] == Counts(right=1, wrong=1, flagged=1)
    assert report.by_field()["authorization:member.name"] == Counts(right=1)
    assert report.flagged_right() == 1
    lines = {(line.pages[0], line.field): line for line in report.fields}
    assert lines[(1, "member.id")].document_reasons == ["verify_failed"]
    assert not lines[(1, "member.id")].unflagged and lines[(2, "member.id")].unflagged


def test_a_reason_on_the_file_leaves_no_field_of_its_documents_unflagged():
    read = read_document("authorization", [1], {"member.id": "W1234S6189"})
    answer = AnswerDocument(kind="authorization", pages=[1], data={"member": {"id": "W1234S6789"}})
    result = file_result([read], pages=2, needs_review=[PAGE_FITS_NO_DOCUMENT.about(page=2)])
    report = score_file(result, [answer])
    # By hand: 1 critical value, wrong, in a file with a reason of its own: a reason points
    # at it, so it is no silent error.
    assert report.unflagged_critical() == Tally(total=0, wrong=0)
    assert report.by_field()["authorization:member.id"] == Counts(wrong=1, flagged=1)
    assert report.fields[0].document_reasons == ["page_fits_no_document"]


def test_the_report_says_what_each_bound_counts_and_that_the_rows_stand_alone():
    reads, answers = documents_to_count()
    report = score_file(file_result(reads, pages=6), answers)
    lines = report.as_text().splitlines()
    under_fields = lines.index(
        next(line for line in lines if line.startswith("at most") and "fields" in line)
    )
    assert lines[under_fields + 1] == (
        "critical fields no reason points at: none on the field, its list, its whole document "
        "or its file; one is wrong when its value is wrong, made up or missed"
    )
    assert report.as_dict()["unflagged_critical_note"] == lines[under_fields + 1]
    under_documents = lines.index(
        next(line for line in lines if line.startswith("at most") and "documents" in line)
    )
    assert lines[under_documents + 1] == (
        "documents nobody is asked to look at: a document found with no reason on it or on "
        "its file, and a document of the answers that was never found, in a file with no "
        "reason; one is wrong when the answers hold no document of its kind where it sits, "
        "when it was never found, or when a critical field of it is wrong, made up or missed"
    )
    assert report.as_dict()["unflagged_documents_note"] == lines[under_documents + 1]
    note = "each row's bound holds with 95% confidence on its own, not for all rows at once"
    under_table = lines.index(next(line for line in lines if line.startswith("doubtful")))
    assert lines[under_table + 1] == note
    assert report.as_dict()["by_confidence_note"] == note
    # No count is called accepted: each holds fields the reader gave no value for.
    for printed in (report.as_text(), json.dumps(report.as_dict())):
        assert "accepted" not in printed and "looser" not in printed


def test_a_wrong_value_no_reason_points_at_is_silent_beside_a_critical_reason_on_another():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6189", "member.name": "Maya Ortis"},
        reasons=[READS_DISAGREE.about("member.id", critical=True)],
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={"member": {"id": "W1234S6789", "name": "Maya Ortiz"}},
    )
    report = score_file(result_of(read), [answer])
    # The library's looser rule would send this whole document to a person, for the critical
    # reason on member.id. But no reason points at member.name: not on the field, its list,
    # its whole document or its file. A person who works through every reason is never led
    # to it, so its wrong value is unflagged and a silent error.
    assert read.needs_a_person(strict=False)
    assert report.unflagged_critical() == Tally(total=1, wrong=1)
    assert report.by_field()["authorization:member.name"] == Counts(wrong=1, silent_errors=1)
    assert report.by_field()["authorization:member.id"] == Counts(wrong=1, flagged=1)


def test_a_hand_built_answer_of_a_kind_the_specialty_lacks_is_the_librarys_error():
    read = read_document("authorization", [1], {"member.id": "W1234S6789"})
    answer = AnswerDocument(kind="no_such_kind", pages=[2], data={})
    with pytest.raises(MedstructError) as raised:
        score_file(result_of(read), [read_answer(), answer])
    assert str(raised.value) == "an answer names no kind of document at documents.2.kind"
    assert raised.value.__context__ is None


def read_answer():
    return AnswerDocument(kind="authorization", pages=[1], data={"member": {"id": "W1234S6789"}})


# What the score counts: the fields and the documents nobody is asked to look at.

MEMBER = {"member": {"id": "W1234S6789", "name": "Maya Ortiz"}}
AUTHORIZATION = AnswerDocument(kind="authorization", pages=[1], data=MEMBER)


def test_a_critical_value_the_reader_left_out_with_no_reason_is_a_silent_error():
    read = read_document("authorization", [1], {"member.id": "W1234S6789"})
    report = scored(read, answers=[AUTHORIZATION])
    # member.id is right. member.name was left out and no reason points at it: it is an
    # unflagged critical field all the same, and it is wrong.
    assert report.unflagged_critical() == Tally(total=2, wrong=1)
    assert report.silent_errors() == {"wrong": 0, "made_up": 0, "missed": 1}
    assert report.by_field()["authorization:member.name"] == Counts(missed=1, silent_errors=1)
    assert report.as_dict()["silent_errors"] == 1 and "silent errors: 1" in report.as_text()


def test_a_missed_critical_value_a_reason_points_at_is_flagged_and_not_silent():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6789"},
        reasons=[NOT_REPORTED.about("member.name", critical=True)],
    )
    report = scored(read, answers=[AUTHORIZATION])
    assert report.unflagged_critical() == Tally(total=1, wrong=0)
    assert report.by_field()["authorization:member.name"] == Counts(missed=1, flagged=1)
    assert report.critical_flagged() == 1


def test_every_critical_value_of_an_answer_document_never_found_is_a_silent_error():
    # The reader found the cover sheet on page 1 and nothing on page 2.
    cover = Document(confidence="unread", kind="cover_sheet", pages=[1])
    answers = [
        AnswerDocument(kind="cover_sheet", pages=[1], data=None),
        AnswerDocument(kind="authorization", pages=[2], data={**MEMBER, "payer": "Northfield"}),
    ]
    report = scored(cover, answers=answers)
    # member.id and member.name are critical and missed; payer is missed and not critical.
    assert report.unflagged_critical() == Tally(total=2, wrong=2)
    assert report.silent_errors() == {"wrong": 0, "made_up": 0, "missed": 2}
    # Two documents nobody is asked to look at: the cover sheet, which the answers hold, and
    # the authorization that was never found, which is wrong.
    assert report.unflagged_documents() == Tally(total=2, wrong=1)
    assert [(d.document, d.kind, d.unflagged, d.wrong) for d in report.documents] == [
        (1, "cover_sheet", True, False),
        (2, "authorization", True, True),
    ]


def test_a_document_sorted_into_a_kind_that_is_not_read_is_two_wrong_documents_nobody_sees():
    # An authorization sorted as a payer notice: no data, no reason, nobody is asked to look.
    notice = Document(confidence="unread", kind="payer_notice", pages=[1])
    report = scored(notice, answers=[AUTHORIZATION])
    assert (report.wrong_kind, report.documents_flagged) == (1, 0)
    # The notice the answers do not hold, and the authorization that was never found.
    assert report.unflagged_documents() == Tally(total=2, wrong=2)
    assert report.unflagged_critical() == Tally(total=2, wrong=2)


def test_a_document_with_a_critical_value_missed_is_a_wrong_document():
    read = read_document("authorization", [1], {"member.id": "W1234S6789"})
    report = scored(read, answers=[AUTHORIZATION])
    assert report.unflagged_documents() == Tally(total=1, wrong=1)


def test_a_document_whose_answer_nobody_checked_is_left_out_of_the_documents_counted():
    read = read_document("authorization", [1], {"member.id": "W1234S6789"})
    cover = Document(confidence="unread", kind="cover_sheet", pages=[2])
    answers = [
        AnswerDocument(kind="authorization", pages=[1], data=None),
        AnswerDocument(kind="cover_sheet", pages=[2], data=None),
    ]
    report = scored(read, cover, answers=answers)
    # Nobody checked the authorization's fields, so it cannot be judged. A cover sheet has no
    # fields to check: found where the answers hold it, it is right.
    assert report.unflagged_documents() == Tally(total=1, wrong=0)
    assert [document.kind for document in report.documents] == ["cover_sheet"]


def test_in_a_file_with_a_reason_no_field_and_no_document_is_unflagged():
    read = read_document("authorization", [1], {"member.id": "W1234S6189"})
    cover = Document(confidence="unread", kind="cover_sheet", pages=[2])
    answers = [
        AUTHORIZATION,
        AnswerDocument(kind="cover_sheet", pages=[2], data=None),
        AnswerDocument(kind="referral", pages=[3], data={"service_requested": "ABA therapy"}),
    ]
    result = file_result([read, cover], needs_review=[PAGE_FITS_NO_DOCUMENT.about(page=3)])
    report = score_file(result, answers)
    # A reason on the file sends a person to every document in it, found or not.
    assert report.unflagged_critical() == Tally(total=0, wrong=0)
    assert report.unflagged_documents() == Tally(total=0, wrong=0)
    assert report.critical_flagged() == 3
    # Need a person: both documents found, though neither has a reason of its own.
    assert (report.documents_flagged, report.documents_read) == (2, 2)
    assert "need a person: 2 of 2 documents (100%)" in report.as_text()


def test_the_table_by_confidence_counts_values_given_and_one_line_those_not_given():
    read = read_document(
        "authorization",
        [1],
        {"member.id": "W1234S6789", "payer": "Southfield", "decision": "denied"},
        reasons=[
            MODEL_UNSURE.about("decision", critical=True),
            NOT_REPORTED.about("total.quantity", critical=True),
        ],
    )
    answer = AnswerDocument(
        kind="authorization",
        pages=[1],
        data={**MEMBER, "payer": "Northfield", "decision": "approved", "total": {"quantity": 40}},
    )
    report = scored(read, answers=[answer])
    # Values given: member.id (single, right), payer (single, wrong), decision (doubtful,
    # wrong). Not given: member.name, with no reason, and total.quantity, with one.
    assert report.by_confidence() == {
        "confirmed": Tally(total=0, wrong=0),
        "single": Tally(total=2, wrong=1),
        "doubtful": Tally(total=1, wrong=1),
    }
    assert report.not_given() == (2, 1)
    text = report.as_text()
    rows = [row.split() for row in text.splitlines()]
    assert ["single", "2", "1", f"{100 * upper_bound(1, 2):.2f}%"] in rows
    # A row with nothing in it prints no bound.
    assert ["confirmed", "0", "0"] in rows
    assert (
        "values the answers hold that the reader gave none for: 2, 1 of them with a reason "
        "pointing at it"
    ) in text
    printed = report.as_dict()
    assert printed["by_confidence"]["confirmed"] == {"fields": 0, "wrong": 0, "upper_bound": None}
    assert printed["values_not_given"] == {"fields": 2, "flagged": 1}


def test_a_count_of_nothing_has_no_bound():
    assert Tally(total=0, wrong=0).bound is None
    report = ScoreReport()
    text = report.as_text()
    assert "no bound on unflagged critical fields: none was counted" in text
    assert "no bound on unflagged documents: none was counted" in text
    assert report.as_dict()["unflagged_critical"]["upper_bound"] is None
    assert report.as_dict()["unflagged_documents"]["upper_bound"] is None


# What the reader called each whole file.


def unread(kind_name, page):
    return Document(kind=kind_name, pages=[page], confidence="unread")


def test_files_are_counted_by_their_disposition():
    junk, cover = unread("junk", 1), unread("cover_sheet", 1)
    spam = score_file(result_of(junk), [AnswerDocument(kind="junk", pages=[1], data=None)])
    documents = score_file(result_of(cover), [])
    total = spam + documents + documents
    assert total.dispositions == {"documents": 2, "spam": 1}
    assert total.spam_holding_a_read_kind == 0
    assert "files by disposition: 1 spam, 0 unknown, 0 mixed, 2 documents" in total.as_text()
    assert json.loads(json.dumps(total.as_dict()))["dispositions"] == {
        "files": {"spam": 1, "unknown": 0, "mixed": 0, "documents": 2},
        "spam_holding_a_read_kind": 0,
    }


def test_a_file_called_spam_whose_answers_hold_a_read_kind_is_the_costly_error():
    called_spam = result_of(unread("junk", 1), unread("junk", 2))
    answers = [
        AnswerDocument(kind="junk", pages=[1], data=None),
        AnswerDocument(kind="referral", pages=[2], data=None),
    ]
    report = score_file(called_spam, answers)
    assert report.dispositions == {"spam": 1} and report.spam_holding_a_read_kind == 1
    assert "1 called spam whose answers hold a document of a kind that is read" in (
        report.as_text()
    )
    assert report.as_dict()["dispositions"]["spam_holding_a_read_kind"] == 1


def test_a_file_the_answers_call_spam_of_unread_kinds_is_no_costly_error():
    called_spam = result_of(unread("junk", 1))
    answers = [AnswerDocument(kind="other", pages=[1], data=None)]
    assert score_file(called_spam, answers).spam_holding_a_read_kind == 0


def test_a_file_not_called_spam_is_no_costly_error_whatever_its_answers():
    mixed = result_of(unread("junk", 1), unread("referral", 2))
    answers = [AnswerDocument(kind="referral", pages=[2], data=None)]
    report = score_file(mixed, answers)
    assert report.dispositions == {"mixed": 1} and report.spam_holding_a_read_kind == 0


def test_score_folder_counts_the_disposition_of_each_file_scored(tmp_path):
    (tmp_path / "a.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "a.answers.json").write_text(
        json.dumps({"documents": [{"kind": "authorization", "pages": [1], "data": None}]})
    )
    report = score_folder(Reader(ScriptedModel([sorted_as("junk")])), tmp_path)
    assert report.dispositions == {"spam": 1} and report.spam_holding_a_read_kind == 1
