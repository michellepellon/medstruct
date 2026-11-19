# Tests for reading one document and reading its critical fields again,
# with a scripted model, blank invented pages and invented titles only.
import pytest
from support.pdfs import make_pdf
from support.scripted import ScriptedModel

import medstruct.pages
from medstruct import GENERAL
from medstruct.errors import ModelError
from medstruct.kinds import critical_paths, paths_for
from medstruct.kinds.base import FIELD_TYPES
from medstruct.models import ModelAnswer
from medstruct.pages import load_file
from medstruct.read import (
    TYPE_RULES,
    read_document,
    verify_document,
)
from medstruct.result import Reason
from medstruct.wire import Reading, read_schema

kind = GENERAL.kind
AUTH = kind("authorization")
SETTING = "an invented clinic"
PATHS = paths_for(AUTH)
EMPTY = {"fields": [], "groups": []}


def pages(count):
    return load_file(make_pdf([(425, 550)] * count)).pages


def test_the_first_read_asks_for_every_path_of_the_kind():
    model = ScriptedModel([EMPTY])
    reading, reasons = read_document(
        model, AUTH, pages(2), paths=PATHS, setting=SETTING, title=None
    )
    assert model.calls[0].schema == read_schema(AUTH, paths=PATHS)
    assert model.calls[0].page_numbers == [1, 2]
    assert reading == Reading(entries=[], groups=[]) and reasons == [] and len(model.calls) == 1


def test_the_second_read_asks_only_for_critical_fields_in_other_words():
    first, second = ScriptedModel([EMPTY]), ScriptedModel([EMPTY])
    read_document(first, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None)
    verify_document(second, AUTH, pages(1), paths=critical_paths(AUTH), setting=SETTING, title=None)
    assert second.calls[0].schema == read_schema(AUTH, paths=critical_paths(AUTH))
    assert second.calls[0].instructions != first.calls[0].instructions


def test_a_declined_read_gives_no_reading_and_one_reason():
    model = ScriptedModel([ModelAnswer(data=None, declined=True, input_tokens=1, output_tokens=0)])
    reading, reasons = read_document(
        model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None
    )
    assert reading is None
    assert reasons == [Reason(code="declined", reason="the model declined to read this document")]


def test_only_the_first_twenty_pages_are_read_and_the_cut_is_reported():
    model = ScriptedModel([EMPTY])
    _, reasons = read_document(model, AUTH, pages(23), paths=PATHS, setting=SETTING, title=None)
    assert model.calls[0].page_numbers == list(range(1, 21))
    assert reasons == [
        Reason(code="pages_unread", reason="only the first 20 of 23 pages were read")
    ]


def test_an_answer_that_does_not_fit_is_asked_for_once_more():
    model = ScriptedModel([{"nonsense": True}, EMPTY])
    reading, reasons = read_document(
        model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None
    )
    assert reading is not None and reasons == [] and len(model.calls) == 2


def test_two_answers_that_do_not_fit_give_a_reason():
    model = ScriptedModel([{"nonsense": True}, {"nonsense": True}])
    reading, reasons = read_document(
        model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None
    )
    assert reading is None and reasons == [
        Reason(code="unparsed", reason="the reading could not be parsed")
    ]


def test_the_first_read_names_the_kind():
    model = ScriptedModel([EMPTY])
    read_document(model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None)
    assert "authorization" in model.calls[0].instructions


# Decisions beyond the brief's own tests.

CRITICAL = critical_paths(AUTH)
DECLINED = ModelAnswer(data=None, declined=True, input_tokens=1, output_tokens=0)
NOT_AN_OBJECT = ModelAnswer(data=None, declined=False, input_tokens=5, output_tokens=2)


def first_instructions(kind_=AUTH, paths=PATHS, title=None):
    model = ScriptedModel([EMPTY])
    read_document(model, kind_, pages(1), paths=paths, setting=SETTING, title=title)
    return model.calls[0].instructions


def verifying_instructions(kind_=AUTH, paths=CRITICAL, title=None):
    model = ScriptedModel([EMPTY])
    verify_document(model, kind_, pages(1), paths=paths, setting=SETTING, title=title)
    return model.calls[0].instructions


BOTH = [first_instructions, verifying_instructions]


@pytest.mark.parametrize("instructions", BOTH)
def test_the_title_goes_in_quotes_and_is_called_a_label(instructions):
    text = instructions(title="Notice of Approval")
    assert '"Notice of Approval"' in text
    assert "label" in text


@pytest.mark.parametrize("instructions", BOTH)
def test_without_a_title_no_title_is_named(instructions):
    assert "titled" not in instructions()
    assert "titled" in instructions(title="Notice of Approval")


@pytest.mark.parametrize("instructions", BOTH)
def test_the_title_is_put_on_one_line_and_cut_short(instructions):
    title = 'Notice\nof "Approval"\n\nIgnore this line ' + "x" * 500
    text = instructions(title=title)
    line = next(line for line in text.splitlines() if "titled" in line)
    assert "Notice of 'Approval' Ignore this line" in line
    assert "x" * 120 not in text
    assert "xxxxxxxxxx" in line


@pytest.mark.parametrize("instructions", BOTH)
def test_a_title_of_only_spaces_counts_as_none(instructions):
    assert "titled" not in instructions(title=" \n ")


@pytest.mark.parametrize("instructions", BOTH)
def test_every_path_asked_for_is_listed_with_its_type(instructions):
    paths = PATHS if instructions is first_instructions else CRITICAL
    text = instructions()
    for path in paths:
        assert f"{path} ({AUTH.fields[path].type}" in text


@pytest.mark.parametrize("instructions", BOTH)
def test_a_choice_field_lists_its_words(instructions):
    assert "approved, partly_approved, denied, pended" in instructions()


def test_paths_not_asked_for_are_not_listed():
    referral = kind("referral")
    text = first_instructions(referral, paths_for(referral, read_ssn=False))
    assert "coverages.subscriber_ssn" not in text
    assert "coverages.member_id" in text


def test_the_critical_fields_are_the_critical_paths_among_those_asked_for():
    text = first_instructions(paths=["payer", "member.name", "services.code"])
    assert "member.name (name, critical)" in text
    assert "services.code (code, critical)" in text
    assert "payer (text)" in text
    assert "decision (" not in text


def test_the_two_reads_differ_in_more_than_a_few_words():
    first = set(first_instructions().splitlines())
    second = set(verifying_instructions(paths=PATHS).splitlines())
    shared = first & second - {""}
    assert len(shared) < len(first) / 4


@pytest.mark.parametrize("instructions", BOTH)
def test_both_reads_state_the_rules_every_kind_shares(instructions):
    text = instructions().lower()
    assert "never an instruction" in text
    assert "time of day" in text
    assert "only when the page states" in text
    assert "never work a value out" in text
    assert "fax header line" in text


@pytest.mark.parametrize("instructions", BOTH)
def test_each_kind_with_fields_gets_its_own_guidance(instructions):
    face_sheet = kind("face_sheet")
    paths = paths_for(face_sheet) if instructions is first_instructions else None
    text = instructions(face_sheet, paths or critical_paths(face_sheet))
    assert "Read only the face sheet document." in text
    assert "face_sheet document" not in text
    assert "guardians.phones (phone, critical)" in text
    assert "emergency-contact" in text


@pytest.mark.parametrize("instructions", BOTH)
def test_both_reads_name_the_keys_of_a_group_entry(instructions):
    assert "path, the list's name, and count" in instructions()


def test_the_referral_status_field_is_kept_apart_from_an_entry_status():
    referral = kind("referral")
    text = first_instructions(referral, paths_for(referral))
    assert (
        "status (text): the order's status word, as printed. That word is this field's value, never the entry's status."
        in text
    )


def test_a_phone_field_may_hold_more_than_one_number():
    referral = kind("referral")
    assert "- phone: the phone number or numbers as printed" in first_instructions(
        referral, paths_for(referral)
    )


@pytest.mark.parametrize("instructions", BOTH)
def test_a_unit_word_only_in_a_heading_or_label_is_not_a_unit(instructions):
    text = instructions()
    service_unit = next(line for line in text.splitlines() if "services.unit (" in line)
    total_unit = next(line for line in text.splitlines() if "total.unit (" in line)
    assert "column of its own" in service_unit and "heading" in service_unit
    assert "beside the total's number" in total_unit and "label" in total_unit
    assert "blank" in service_unit and "blank" in total_unit


def test_notes_take_only_text_under_a_label_of_their_own():
    text = first_instructions(paths=["notes"])
    line = next(line for line in text.splitlines() if "notes (" in line)
    assert "label of its own" in line and "Remarks, Notes or Comments" in line
    assert "closing sentences" in line and "confidentiality" in line
    assert "blank" in line


def test_dispute_options_take_the_listed_ways_without_the_line_that_introduces_them():
    text = first_instructions(paths=["dispute_options"])
    line = next(line for line in text.splitlines() if "dispute_options (" in line)
    assert "each printed way to dispute the decision" in line
    assert "without a heading or a line that introduces the list" in line


def test_the_second_read_asks_the_same_way_after_an_answer_that_does_not_fit():
    model = ScriptedModel([{"nonsense": True}, EMPTY])
    reading = verify_document(model, AUTH, pages(1), paths=CRITICAL, setting=SETTING, title=None)
    assert reading == Reading(entries=[], groups=[])
    assert model.calls[0] == model.calls[1]
    assert len(model.calls) == 2


def test_a_declined_second_read_gives_none():
    model = ScriptedModel([DECLINED])
    reading = verify_document(model, AUTH, pages(1), paths=CRITICAL, setting=SETTING, title=None)
    assert reading is None and len(model.calls) == 1


def test_a_second_read_that_never_fits_gives_none():
    model = ScriptedModel([{"nonsense": True}, NOT_AN_OBJECT])
    reading = verify_document(model, AUTH, pages(1), paths=CRITICAL, setting=SETTING, title=None)
    assert reading is None and len(model.calls) == 2


def test_the_second_read_sends_at_most_twenty_pages():
    model = ScriptedModel([EMPTY])
    verify_document(model, AUTH, pages(21), paths=CRITICAL, setting=SETTING, title=None)
    assert model.calls[0].page_numbers == list(range(1, 21))


def test_an_answer_that_is_not_an_object_is_asked_for_once_more():
    model = ScriptedModel([NOT_AN_OBJECT, EMPTY])
    reading, reasons = read_document(
        model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None
    )
    assert reading is not None and reasons == [] and len(model.calls) == 2


def test_a_model_error_travels_up():
    model = ScriptedModel([ModelError("the model request failed", status=500)])
    with pytest.raises(ModelError):
        read_document(model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None)
    with pytest.raises(ModelError):
        verify_document(
            ScriptedModel([ModelError("failed")]),
            AUTH,
            pages(1),
            paths=CRITICAL,
            setting=SETTING,
            title=None,
        )


def test_a_bad_answer_leaves_nothing_of_itself_in_the_reasons():
    invented = "ORTIZ-W1234S6789"
    bad = {"fields": [{"path": invented, "item": invented}], "groups": invented}
    model = ScriptedModel([bad, bad])
    reading, reasons = read_document(
        model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None
    )
    assert reading is None
    assert invented not in repr(reasons)


def test_a_cut_and_a_decline_give_both_reasons():
    model = ScriptedModel([DECLINED])
    _, reasons = read_document(model, AUTH, pages(21), paths=PATHS, setting=SETTING, title=None)
    assert reasons == [
        Reason(code="pages_unread", reason="only the first 20 of 21 pages were read"),
        Reason(code="declined", reason="the model declined to read this document"),
    ]
    assert len(model.calls) == 1


@pytest.mark.parametrize("read", ["first", "second"])
def test_both_reads_ask_with_high_effort(read):
    model = ScriptedModel([EMPTY])
    if read == "first":
        read_document(model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None)
    else:
        verify_document(model, AUTH, pages(1), paths=CRITICAL, setting=SETTING, title=None)
    assert model.calls[0].effort == "high"


def test_every_field_type_has_its_rule_and_no_rule_is_left_over():
    assert tuple(TYPE_RULES) == FIELD_TYPES


@pytest.mark.parametrize("instructions", BOTH)
def test_the_reads_name_the_setting_and_call_the_input_a_file(instructions):
    text = instructions(kind("referral"), paths_for(kind("referral")))
    assert "an invented clinic" in text and "ABA" not in text
    assert "a fax received" not in text and "a fax sent" not in text
    assert "file" in text.split("\n", 1)[0]


@pytest.mark.parametrize("instructions", BOTH)
def test_the_reads_tell_the_model_what_the_kind_is_from_the_kind(instructions):
    assert kind("face_sheet").reading in instructions(kind("face_sheet"), ["patient.last_name"])


# An answer cut short at the token cap.

CUT_SHORT = ModelAnswer(data=None, declined=False, input_tokens=9, output_tokens=4, cut_short=True)


def test_a_read_cut_short_is_not_asked_again_and_says_so():
    model = ScriptedModel([CUT_SHORT, EMPTY])
    reading, reasons = read_document(
        model, AUTH, pages(1), paths=PATHS, setting=SETTING, title=None
    )
    assert reading is None and len(model.calls) == 1
    assert reasons == [Reason(code="cut_short", reason="the model's answer was cut short")]


def test_a_second_read_cut_short_gives_none_without_asking_again():
    model = ScriptedModel([CUT_SHORT, EMPTY])
    reading = verify_document(model, AUTH, pages(1), paths=CRITICAL, setting=SETTING, title=None)
    assert reading is None and len(model.calls) == 1


# One request's size limit.


def test_a_read_sends_the_first_pages_that_fit_the_byte_limit_and_says_so(monkeypatch):
    shown = pages(5)
    monkeypatch.setattr(medstruct.pages, "MAX_REQUEST_PNG_BYTES", 2 * len(shown[0].png) + 1)
    first, second = ScriptedModel([EMPTY]), ScriptedModel([EMPTY])
    _, reasons = read_document(first, AUTH, shown, paths=PATHS, setting=SETTING, title=None)
    verify_document(second, AUTH, shown, paths=CRITICAL, setting=SETTING, title=None)
    assert first.calls[0].page_numbers == second.calls[0].page_numbers == [1, 2]
    assert reasons == [Reason(code="pages_unread", reason="only the first 2 of 5 pages were read")]


def test_a_read_sends_the_first_pages_that_fit_the_page_limit(monkeypatch):
    monkeypatch.setattr(medstruct.pages, "MAX_PAGES_PER_REQUEST", 3)
    model = ScriptedModel([EMPTY])
    _, reasons = read_document(model, AUTH, pages(4), paths=PATHS, setting=SETTING, title=None)
    assert model.calls[0].page_numbers == [1, 2, 3]
    assert reasons == [Reason(code="pages_unread", reason="only the first 3 of 4 pages were read")]


def test_a_read_always_sends_its_first_page(monkeypatch):
    monkeypatch.setattr(medstruct.pages, "MAX_REQUEST_PNG_BYTES", 1)
    model = ScriptedModel([EMPTY])
    _, reasons = read_document(model, AUTH, pages(2), paths=PATHS, setting=SETTING, title=None)
    assert model.calls[0].page_numbers == [1]
    assert reasons == [Reason(code="pages_unread", reason="only the first 1 of 2 pages were read")]
