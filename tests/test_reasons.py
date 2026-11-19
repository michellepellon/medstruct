# Tests for the list of reasons: each has a stable code and its sentence, the README
# names every code, and no other module makes a reason of its own.
import re
from pathlib import Path

from medstruct import Reason, reasons
from medstruct.reasons import Why

ROOT = Path(__file__).parents[1]
SOURCE = ROOT / "src" / "medstruct"

# Every reason the module declares, found in the module itself, so none can be left out.
REASONS = [value for value in vars(reasons).values() if isinstance(value, Why)]

# The codes a program acts on. They bind: a code changes only with a breaking release.
CODES = {
    "reads_disagree": "the reads disagree",
    "item_counts_differ": "the reads found a different number of items",
    "not_reported": "a read did not report it",
    "model_unsure": "the model is unsure",
    "read_twice": "read twice in one answer with different values",
    "century_in_doubt": "a two-digit year could be another century",
    "fits_no_field": "an entry in the reading fits no field",
    "count_and_items_differ": "the list's count and its items differ",
    "empty_item": "an item of the list is empty",
    "declined": "the model declined to read this document",
    "unparsed": "the reading could not be parsed",
    "cut_short": "the model's answer was cut short",
    "pages_unread": "only the first {sent} of {pages} pages were read",
    "no_format": "no format for this kind of document",
    "verify_failed": "a verifying read failed",
    "cannot_be_read": "cannot be read",
    "page_not_shown": "its page is not one the read was shown",
    "no_document": "the file holds no document",
    "page_fits_no_document": "page {page} fits no document",
    "never_started": "page {page} continues a document that never started",
    "blank_page_has_marks": "page {page} was called blank and was not read, but it has marks on it",
    "start_after_end": "start is after end",
    "future_birth": "birth date is in the future",
    "fails_npi_check": "fails the NPI check",
    "not_a_diagnosis_code": "does not have the form of a diagnosis code",
    "diagnosis_code_not_listed": (
        "diagnosis code is not in the ICD-10-CM lists for fiscal years 2026 and 2027 "
        "or the ICD-9-CM list"
    ),
    "code_not_listed": "billing code is not in the table for these dates",
    "phone_not_ten_digits": "phone number does not have ten digits",
    "not_converted": "could not be read as a {type}",
}


def test_every_reason_has_its_agreed_code_and_sentence():
    assert {why.code: why.text for why in REASONS} == CODES


def test_codes_are_short_snake_case_names_given_once():
    codes = [why.code for why in REASONS]
    assert len(codes) == len(set(codes))
    assert all(re.fullmatch(r"[a-z]+(?:_[a-z]+)*", code) for code in codes)


def test_each_reason_is_a_module_constant_named_for_its_code():
    for name, value in vars(reasons).items():
        if isinstance(value, Why):
            assert name == value.code.upper()


def test_a_reason_for_a_field_carries_the_code_and_the_sentence():
    made = reasons.READS_DISAGREE.about("member.id", critical=True)
    assert made == Reason(
        code="reads_disagree", field="member.id", reason="the reads disagree", critical=True
    )


def test_a_reason_without_a_field_is_not_critical_by_default():
    made = reasons.VERIFY_FAILED.about()
    assert (made.field, made.critical) == (None, False)


def test_a_sentence_with_numbers_is_filled_in():
    made = reasons.PAGES_UNREAD.about(sent=20, pages=23)
    assert (made.code, made.reason) == ("pages_unread", "only the first 20 of 23 pages were read")


def test_the_code_comes_first_in_the_json_and_says_a_program_should_act_on_it():
    made = Why("example", "an example").about("payer")
    assert list(made.model_dump()) == ["code", "field", "reason", "critical"]
    description = Reason.model_json_schema()["properties"]["code"]["description"]
    assert "program" in description and "person" in description


def test_the_readme_names_every_code():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    missing = [why.code for why in REASONS if f"`{why.code}`" not in readme]
    assert missing == []


def test_no_module_but_the_list_of_reasons_makes_a_reason():
    makers = [
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*.py")
        if path.name != "reasons.py"
        and re.search(r"(?<!class )\bReason\(", path.read_text("utf-8"))
    ]
    assert makers == []


def test_the_result_types_import_nothing_from_the_library():
    assert "from medstruct" not in (SOURCE / "result.py").read_text(encoding="utf-8")
