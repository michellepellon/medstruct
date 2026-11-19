# Tests for the checks on a document's typed data: the value checks a field names, the
# phone check by type, and the rules a kind lists, with invented values only.
from datetime import date

import pytest
from pydantic import Field
from support.readings import entry, reading

from medstruct import GENERAL
from medstruct.checks import (
    _ICD9,
    _ICD10,
    VALUE_CHECKS,
    CodeInTable,
    NpiWhenLabelled,
    StartNotAfterEnd,
    diagnosis_code_fault,
    npi_is_valid,
    run_checks,
)
from medstruct.codes import ABA_CODES, CodeTable, icd9cm_codes, icd10cm_codes
from medstruct.errors import MedstructError
from medstruct.kinds import FieldSpec, Kind, paths_for
from medstruct.kinds.base import Date, Extracted, Text
from medstruct.reasons import NOT_A_DIAGNOSIS_CODE, START_AFTER_END
from medstruct.result import Reason
from medstruct.wire import to_document_data

kind = GENERAL.kind
AUTH = kind("authorization")
REFERRAL = kind("referral")
FACE_SHEET = kind("face_sheet")
TODAY = date(2026, 11, 16)
PHONE = "phone number does not have ten digits"


def check(k, *entries, code_table=ABA_CODES):
    data, _, _ = to_document_data(k, reading(*entries), today=TODAY, paths=paths_for(k))
    return run_checks(k, data, today=TODAY, code_table=code_table)


# The brief's tests.


def test_the_npi_check_digit():
    assert (
        npi_is_valid("1234567893") and not npi_is_valid("1234567890") and not npi_is_valid("12345")
    )


def has_the_form(code):
    """Whether a code has a diagnosis code's form, in a list or not: the check gives a code of
    neither form its own reason."""
    return diagnosis_code_fault(code) is not NOT_A_DIAGNOSIS_CODE


def test_diagnosis_codes_with_or_without_the_dot():
    assert all(has_the_form(code) for code in ("F84.0", "F840", "299.00", "V79.3"))
    assert not has_the_form("84.0X") and not has_the_form("AUTISM")


def test_a_code_outside_its_dates_is_not_listed():
    assert ABA_CODES.lists("0373T", date(2026, 6, 1)) and not ABA_CODES.lists(
        "0373T", date(2027, 2, 1)
    )
    assert ABA_CODES.lists("97180", date(2027, 2, 1)) and not ABA_CODES.lists(
        "97180", date(2026, 6, 1)
    )
    assert ABA_CODES.lists("H0032", date(2026, 6, 1)) and not ABA_CODES.lists(
        "12345", date(2026, 6, 1)
    )


def test_a_failed_check_adds_a_reason_and_keeps_the_value():
    data, _, _ = to_document_data(
        AUTH,
        reading(
            entry("services.code", 1, "0373T"),
            entry("services.start", 1, "02/01/2027"),
            entry("services.end", 1, "01/01/2027"),
            groups=[("services", 1)],
        ),
        today=date(2026, 11, 16),
        paths=paths_for(AUTH),
    )
    reasons = run_checks(AUTH, data, today=date(2026, 11, 16), code_table=ABA_CODES)
    assert (
        Reason(
            code="code_not_listed",
            field="services.1.code",
            reason="billing code is not in the table for these dates",
            critical=True,
        )
        in reasons
    )
    assert (
        Reason(
            code="start_after_end",
            field="services.1.start",
            reason="start is after end",
            critical=True,
        )
        in reasons
    )
    assert data.services[0].code == "0373T"


def test_an_npi_is_checked_only_where_the_page_calls_it_one():
    data, _, _ = to_document_data(
        AUTH,
        reading(
            entry("requesting_provider.number", 0, "1234567890"),
            entry("requesting_provider.number_label", 0, "Provider Name and Number"),
        ),
        today=date(2026, 11, 16),
        paths=paths_for(AUTH),
    )
    assert run_checks(AUTH, data, today=date(2026, 11, 16), code_table=ABA_CODES) == []


# The code forms and the table.


def test_icd_ten_needs_a_digit_or_a_second_and_icd_nine_has_v_and_e_codes():
    assert has_the_form("F84") and has_the_form("Z13.41") and has_the_form("E849.0")
    assert has_the_form("f84.0") and has_the_form(" F84.0 ") and has_the_form("QA0.0101")
    assert not has_the_form("FB4.0") and not has_the_form("F84.01234")
    assert not has_the_form("F84.")


# These two walks catch a refresh that brings a code of a new shape: a code in a packaged list
# that its system's form refuses would be called "not a diagnosis code".


def _with_icd9_dot(code):
    place = 4 if code.startswith("E") else 3
    return code[:place] + "." + code[place:] if len(code) > place else code


def test_every_listed_icd10cm_code_has_the_icd10_form_and_passes():
    for code in sorted(icd10cm_codes()):
        written = [code] if len(code) == 3 else [code, f"{code[:3]}.{code[3:]}"]
        assert all(_ICD10.fullmatch(w) for w in written), code
        assert all(diagnosis_code_fault(w) is None for w in written), code


def test_every_listed_icd9cm_code_has_the_icd9_form_and_passes():
    for code in sorted(icd9cm_codes()):
        written = {code, _with_icd9_dot(code)}
        assert all(_ICD9.fullmatch(w) for w in written), code
        assert all(diagnosis_code_fault(w) is None for w in written), code


def test_a_code_with_no_dates_is_listed_on_any_date():
    assert ABA_CODES.lists("S5110", date(1990, 1, 1)) and ABA_CODES.lists("S5110", date(2099, 1, 1))
    assert ABA_CODES.lists("97153", date(2019, 1, 1)) and not ABA_CODES.lists(
        "97153", date(2018, 12, 31)
    )
    assert ABA_CODES.lists("0373T", date(2026, 12, 31))


def test_the_table_lists_every_row_of_the_brief():
    on_2026 = ["97151", "97152", "97153", "97154", "97155", "97156", "97157", "97158"]
    on_2026 += ["0362T", "0373T"]
    on_2027 = ["97148", "97149", "97159", "97160", "97173", "97180"]
    undated = ["H0031", "H0032", "H2012", "H2014", "H2019", "S5110", "S5111", "99366", "99368"]
    assert all(ABA_CODES.lists(c, date(2026, 6, 1)) for c in on_2026 + undated)
    assert all(ABA_CODES.lists(c, date(2027, 6, 1)) for c in on_2027 + undated)
    assert not any(ABA_CODES.lists(c, date(2026, 6, 1)) for c in on_2027)


def test_a_service_line_without_a_start_is_checked_for_today():
    reasons = check(AUTH, entry("services.code", 1, "97180"))
    assert reasons == [
        Reason(
            code="code_not_listed",
            field="services.1.code",
            reason="billing code is not in the table for these dates",
            critical=True,
        )
    ]
    assert check(AUTH, entry("services.code", 1, "97153")) == []


CODE_NOT_LISTED = Reason(
    code="code_not_listed",
    field="services.1.code",
    reason="billing code is not in the table for these dates",
    critical=True,
)


def test_a_code_listed_from_the_start_of_its_line_passes_before_that_date():
    reasons = check(
        AUTH, entry("services.code", 1, "97180"), entry("services.start", 1, "01/15/2027")
    )
    assert reasons == []


def test_a_code_retired_before_its_line_ends_is_flagged():
    reasons = check(
        AUTH,
        entry("services.code", 1, "0373T"),
        entry("services.start", 1, "12/01/2026"),
        entry("services.end", 1, "05/31/2027"),
    )
    assert reasons == [CODE_NOT_LISTED]


def test_a_line_without_dates_is_checked_on_the_authorized_period():
    assert (
        check(
            AUTH,
            entry("services.code", 1, "97180"),
            entry("authorized_period.start", 0, "01/15/2027"),
        )
        == []
    )
    reasons = check(
        AUTH,
        entry("services.code", 1, "0373T"),
        entry("authorized_period.start", 0, "12/01/2026"),
        entry("authorized_period.end", 0, "05/31/2027"),
    )
    assert reasons == [CODE_NOT_LISTED]


# Dates.


def test_each_pair_of_dates_names_its_start():
    reasons = check(
        AUTH,
        entry("authorized_period.start", 0, "12/01/2026"),
        entry("authorized_period.end", 0, "11/01/2026"),
        entry("requested_period.start", 0, "12/01/2026"),
        entry("requested_period.end", 0, "11/01/2026"),
    )
    assert reasons == [
        Reason(
            code="start_after_end",
            field="authorized_period.start",
            reason="start is after end",
            critical=True,
        ),
        Reason(
            code="start_after_end",
            field="requested_period.start",
            reason="start is after end",
            critical=False,
        ),
    ]


def test_referral_and_coverage_dates_are_checked():
    reasons = check(
        REFERRAL,
        entry("valid_from", 0, "12/01/2026"),
        entry("valid_to", 0, "11/01/2026"),
        entry("coverages.effective_from", 2, "12/01/2026"),
        entry("coverages.effective_to", 2, "11/01/2026"),
    )
    assert {r.field for r in reasons} == {"valid_from", "coverages.2.effective_from"}
    assert all(r.code == "start_after_end" and not r.critical for r in reasons)


def test_a_pair_with_one_date_missing_or_in_order_is_not_checked():
    assert check(AUTH, entry("authorized_period.start", 0, "12/01/2026")) == []
    assert check(AUTH, entry("authorized_period.end", 0, "12/01/2026")) == []
    assert (
        check(
            AUTH,
            entry("authorized_period.start", 0, "12/01/2026"),
            entry("authorized_period.end", 0, "12/01/2026"),
        )
        == []
    )


def test_a_birth_date_after_today_is_flagged():
    reasons = check(REFERRAL, entry("patient.birth_date", 0, "11/17/2026"))
    assert reasons == [
        Reason(
            code="future_birth",
            field="patient.birth_date",
            reason="birth date is in the future",
            critical=True,
        )
    ]
    assert check(REFERRAL, entry("patient.birth_date", 0, "11/16/2026")) == []
    assert check(AUTH, entry("member.birth_date", 0, "01/01/2030"))[0].field == "member.birth_date"


# NPI.


def test_an_npi_labelled_in_any_case_is_checked():
    reasons = check(
        AUTH,
        entry("servicing_provider.number", 0, "1234567890"),
        entry("servicing_provider.number_label", 0, "Provider npi"),
    )
    assert reasons == [
        Reason(
            code="fails_npi_check",
            field="servicing_provider.number",
            reason="fails the NPI check",
            critical=False,
        )
    ]


def test_a_referring_npi_is_always_checked():
    assert check(REFERRAL, entry("referring_provider.npi", 0, "1234567893")) == []
    assert check(REFERRAL, entry("referring_provider.npi", 0, "1234567890")) == [
        Reason(
            code="fails_npi_check",
            field="referring_provider.npi",
            reason="fails the NPI check",
            critical=False,
        )
    ]


# Diagnosis codes.


def test_a_diagnosis_code_of_neither_form_is_flagged_with_its_item():
    reasons = check(
        REFERRAL, entry("diagnoses.code", 1, "F84.0"), entry("diagnoses.code", 2, "AUTISM")
    )
    assert reasons == [
        Reason(
            code="not_a_diagnosis_code",
            field="diagnoses.2.code",
            reason="does not have the form of a diagnosis code",
            critical=False,
        )
    ]


def diagnosis_reasons(*codes):
    """The codes of the reasons each diagnosis code gets on a referral, by item."""
    found = check(REFERRAL, *(entry("diagnoses.code", n, c) for n, c in enumerate(codes, 1)))
    return [(r.field, r.code) for r in found]


NOT_LISTED = "diagnosis_code_not_listed"
NOT_LISTED_SENTENCE = (
    "diagnosis code is not in the ICD-10-CM lists for fiscal years 2026 and 2027 "
    "or the ICD-9-CM list"
)


def test_a_listed_diagnosis_code_passes_with_or_without_its_dot_in_any_case():
    assert diagnosis_reasons("F84.0", "F840", "f84.0", " f840 ") == []


def test_a_header_code_that_is_not_billable_is_listed():
    # F84 and Z00 are categories, Z00.0 a subcategory: none of them can be billed.
    assert diagnosis_reasons("F84", "Z00", "Z00.0") == []


def test_a_code_of_icd_ten_form_that_does_not_exist_is_not_listed():
    assert check(REFERRAL, entry("diagnoses.code", 1, "F84.6")) == [
        Reason(
            code=NOT_LISTED,
            field="diagnoses.1.code",
            reason=NOT_LISTED_SENTENCE,
            critical=False,
        )
    ]


def test_the_letter_o_where_a_zero_belongs_is_not_listed():
    assert diagnosis_reasons("F84.O", "f84o") == [
        ("diagnoses.1.code", NOT_LISTED),
        ("diagnoses.2.code", NOT_LISTED),
    ]


def test_a_listed_icd_ten_code_of_icd_nine_form_passes_without_its_dot():
    # E11.9 and V00.01 written without the dot, as claim forms write them, also fit the
    # ICD-9 form.
    assert {"E119", "V0001"} <= icd10cm_codes() and not {"E119", "V0001"} & icd9cm_codes()
    assert diagnosis_reasons("E119", "V0001", "E11.9", "V00.01") == []


def test_a_near_miss_of_an_icd_ten_code_of_icd_nine_form_is_not_listed_without_its_dot():
    assert diagnosis_reasons("E129", "E12.9", "V9999") == [
        ("diagnoses.1.code", NOT_LISTED),
        ("diagnoses.2.code", NOT_LISTED),
        ("diagnoses.3.code", NOT_LISTED),
    ]


def test_an_icd_nine_code_passes_with_or_without_its_dot_and_so_do_its_headers():
    assert diagnosis_reasons("299.00", "29900", "299.0", "299") == []


def test_an_icd_nine_code_that_does_not_exist_is_not_listed():
    assert diagnosis_reasons("299.5", "29902") == [
        ("diagnoses.1.code", NOT_LISTED),
        ("diagnoses.2.code", NOT_LISTED),
    ]


def test_v_and_e_codes_of_each_system_pass():
    # ICD-10-CM: V00.01 and E11.9. ICD-9-CM only: V03.81 and E849.0.
    assert {"V0381", "E8490"} <= icd9cm_codes() and not {"V0381", "E8490"} & icd10cm_codes()
    assert diagnosis_reasons("V00.01", "E11.9", "V03.81", "V0381", "E849.0", "E8490") == []


def test_a_code_of_neither_form_gets_only_the_form_reason():
    assert diagnosis_reasons("AUTISM", "F84.01234") == [
        ("diagnoses.1.code", "not_a_diagnosis_code"),
        ("diagnoses.2.code", "not_a_diagnosis_code"),
    ]


class _Coded(Extracted):
    code: Text = None


def test_the_listing_reason_is_critical_exactly_when_its_field_is():
    for critical in (True, False):
        coded = Kind(
            "coded",
            "an invented page.",
            _Coded,
            {"code": FieldSpec("code", critical, note="the code.", check="diagnosis_code")},
            {},
            reading="An invented page.",
        )
        found = run_checks(coded, _Coded(code="F84.6"), today=TODAY, code_table=None)
        assert [(r.code, r.critical) for r in found] == [(NOT_LISTED, critical)]


# Each code of the two reviews' grids with the one reason it gets, or None.
GRID = {
    **dict.fromkeys(
        (
            *("F84.0", "f84.0", "f840", "F840", " F84.0 ", "\tf84.0\n", "\xa0F84.0\xa0"),
            *("F84", "Z00", "Z00.0", "Z00.00", "Z0000", "A00", "I10", "Z13.41", "E84", "V38"),
            *("V92", "S72.001A", "S72001A", "s72.001a", "E11.9", "e119", "E119", "E1165"),
            *("V00.01", "v0001", "V0001", "299.00", "29900", "299.0", "299", "2990", "110"),
            *("042", "V08", "V79", "V79.3", "v79.3", "V793", "E849.0", "e849.0", "E8490"),
            *("E849", "E030", "E000.0", "V03.81", "V0381"),
        ),
        None,
    ),
    **dict.fromkeys(
        (
            *("F84.6", "f84.6", "f846", "Z99.99", "S72.001Z", "K84.0", "F84.O", "f84o"),
            *("F8I.0", "E12.9", "E129", "V9999", "2995", "299.5", "29902", "000", "E9999"),
            *("E999.9", "E00.00", "E84.90", "E116.5"),
        ),
        NOT_LISTED,
    ),
    **dict.fromkeys(
        (
            *("", "   ", ".", "F84.", "f84.0.", "F84..0", "F8.40", "F.840", "2990.0"),
            *("29.900", "E84.9.0", "299.", "V000.1", "AUTISM", "F84.01234", "A0", "FO4"),
            *("1I0", "Il0", "F84 0", " f 84.0", "F84-0", "F84,0", "F84\x000", "F84\xa00"),
            *("F84\u200b0", "\uff26\uff18\uff14\uff0e\uff10", "F\u0668\u0664\u0660"),
            *("F84.\uff10", "\u00e984.0", "\u00df12", "F" * 5000),
        ),
        "not_a_diagnosis_code",
    ),
}


@pytest.mark.parametrize("code", GRID)
def test_each_diagnosis_code_gets_its_one_reason_or_none(code):
    coded = Kind(
        "coded",
        "an invented page.",
        _Coded,
        {"code": FieldSpec("code", note="the code.", check="diagnosis_code")},
        {},
        reading="An invented page.",
    )
    found = run_checks(coded, _Coded(code=code), today=TODAY, code_table=None)
    assert [r.code for r in found] == ([] if GRID[code] is None else [GRID[code]])


def test_a_code_is_looked_up_only_in_the_list_of_its_form():
    # E000.0 and E849.0 are ICD-9 codes; with the dot in the ICD-10 place they are neither.
    # E11.65 is an ICD-10 code; with the dot in the ICD-9 place it is neither.
    assert {"E0000", "E8490"} <= icd9cm_codes() and "E1165" in icd10cm_codes()
    assert diagnosis_reasons("E00.00", "E84.90", "E116.5") == [
        ("diagnoses.1.code", NOT_LISTED),
        ("diagnoses.2.code", NOT_LISTED),
        ("diagnoses.3.code", NOT_LISTED),
    ]
    assert diagnosis_reasons("E000.0", "E849.0", "E11.65", "E0000", "E8490", "E1165") == []


def test_a_code_not_listed_keeps_its_value():
    data, _, _ = to_document_data(
        REFERRAL,
        reading(entry("diagnoses.code", 1, "F84.O")),
        today=TODAY,
        paths=paths_for(REFERRAL),
    )
    before = data.model_dump()
    assert len(run_checks(REFERRAL, data, today=TODAY, code_table=ABA_CODES)) == 1
    assert data.model_dump() == before


# Phones.


def test_labelled_numbers_with_extensions_pass():
    assert (
        check(
            REFERRAL,
            entry("patient.phones", 0, "Home: 303-555-0101 Mobile: (303) 555-0102"),
            entry("referring_provider.phone", 0, "1-303-555-0103 ext 12"),
            entry("referring_provider.fax", 0, "303.555.0104 x12"),
        )
        == []
    )
    assert check(REFERRAL, entry("patient.phones", 0, "303-555-0101 Ext. 4567")) == []


def test_a_field_with_short_numbers_gets_one_reason_however_many_are_short():
    reasons = check(
        FACE_SHEET,
        entry("guardians.phones", 1, "Home: 303-555-010 Work: 555-0102 Cell: 303-555-0103"),
    )
    assert reasons == [
        Reason(code="phone_not_ten_digits", field="guardians.1.phones", reason=PHONE, critical=True)
    ]


def test_every_phone_field_of_every_kind_is_checked():
    for k, path, item in [
        (REFERRAL, "patient.phones", 0),
        (REFERRAL, "guardians.phones", 1),
        (REFERRAL, "referring_provider.phone", 0),
        (REFERRAL, "referring_provider.fax", 0),
        (FACE_SHEET, "patient.phones", 0),
        (FACE_SHEET, "guardians.phones", 1),
    ]:
        reasons = check(k, entry(path, item, "555-0101"))
        assert [r.code for r in reasons] == ["phone_not_ten_digits"], path


@pytest.mark.parametrize(
    "text",
    [
        "303 555 0101 303 555 0102",
        "303-555-0101\n303-555-0102",
        "+1 (303) 555-0101",
        "1 303 555 0101 Cell 303.555.0102",
        "(303)555-0101",
    ],
)
def test_numbers_are_found_by_their_shape(text):
    assert check(FACE_SHEET, entry("guardians.phones", 1, text)) == []


@pytest.mark.parametrize(
    ("text", "flagged"),
    [("303-555-01012", 1), ("303 555 0101 555 0102", 1), ("303-555-0101 Line 2", 0)],
)
def test_a_run_of_digits_that_is_not_a_phone_number_is_flagged(text, flagged):
    reasons = check(FACE_SHEET, entry("guardians.phones", 1, text))
    assert (
        reasons
        == [
            Reason(
                code="phone_not_ten_digits", field="guardians.1.phones", reason=PHONE, critical=True
            )
        ]
        * flagged
    )


def test_the_word_fax_before_a_number_is_not_read_as_an_extension():
    assert check(REFERRAL, entry("patient.phones", 0, "Fax 303-555-0104")) == []


# A check never changes a value.


def test_checks_keep_every_value():
    data, _, _ = to_document_data(
        REFERRAL,
        reading(
            entry("patient.phones", 0, "555-0101"),
            entry("referring_provider.npi", 0, "1234567890"),
            entry("diagnoses.code", 1, "AUTISM"),
        ),
        today=TODAY,
        paths=paths_for(REFERRAL),
    )
    before = data.model_dump()
    assert len(run_checks(REFERRAL, data, today=TODAY, code_table=ABA_CODES)) == 3
    assert data.model_dump() == before


def test_an_npi_printed_with_spaces_or_dashes_is_read_as_its_digits():
    assert npi_is_valid("1234 567 893") and npi_is_valid("1234-567-893")
    assert not npi_is_valid("1234-567-890")
    assert check(REFERRAL, entry("referring_provider.npi", 0, "1234 567 893")) == []
    assert check(REFERRAL, entry("referring_provider.npi", 0, "1234 567 890")) == [
        Reason(
            code="fails_npi_check",
            field="referring_provider.npi",
            reason="fails the NPI check",
            critical=False,
        )
    ]


def test_an_extension_written_with_a_number_sign_is_part_of_its_number():
    assert check(REFERRAL, entry("patient.phones", 0, "303-555-0101 ext #12")) == []
    assert check(REFERRAL, entry("patient.phones", 0, "303-555-0101 #12")) == []


# The checks a field names and the rules a kind lists.


class _Invented(Extracted):
    child_birth_date: Date = None
    visit_date: Date = None
    valid_from: Date = None
    valid_to: Date = None


def invented(*rules, birth_check="birth_date"):
    return Kind(
        "invented",
        "an invented page.",
        _Invented,
        {
            "child_birth_date": FieldSpec(
                "date", note="the child's date of birth.", check=birth_check
            ),
            "visit_date": FieldSpec("date", note="the date of the visit."),
            "valid_from": FieldSpec("date", note="the date it is valid from."),
            "valid_to": FieldSpec("date", note="the date it is valid to."),
        },
        {},
        reading="An invented page.",
        rules=rules,
    )


def test_a_field_gets_the_value_check_it_names_and_no_other():
    late = _Invented(child_birth_date=date(2027, 1, 1), visit_date=date(2027, 1, 1))
    assert run_checks(invented(), late, today=TODAY, code_table=None) == [
        Reason(code="future_birth", field="child_birth_date", reason="birth date is in the future")
    ]
    assert run_checks(invented(birth_check=None), late, today=TODAY, code_table=None) == []


def test_the_value_checks_are_named_in_one_table():
    assert set(VALUE_CHECKS) == {"npi", "diagnosis_code", "birth_date"}


def test_a_kind_naming_a_check_the_library_lacks_is_refused():
    with pytest.raises(ValueError, match="invented.*child_birth_date.*check"):
        invented(birth_check="zodiac")


def test_each_value_check_reads_one_type_of_field():
    assert {name: check.field_type for name, check in VALUE_CHECKS.items()} == {
        "npi": "id",
        "diagnosis_code": "code",
        "birth_date": "date",
    }


def test_a_kind_naming_a_check_on_a_field_of_another_type_is_refused():
    class _Note(Extracted):
        born: Text = None

    with pytest.raises(ValueError, match="note.*born.*birth_date.*date"):
        Kind(
            "note",
            "an invented note.",
            _Note,
            {"born": FieldSpec("text", note="the date of birth.", check="birth_date")},
            {},
            reading="An invented note.",
        )


def test_a_kind_gets_the_rules_it_lists_and_no_other():
    backwards = _Invented(valid_from=date(2027, 1, 1), valid_to=date(2026, 1, 1))
    assert run_checks(invented(), backwards, today=TODAY, code_table=None) == []
    pair = StartNotAfterEnd("valid_from", "valid_to")
    assert run_checks(invented(pair), backwards, today=TODAY, code_table=None) == [
        Reason(code="start_after_end", field="valid_from", reason="start is after end")
    ]


class _Careless:
    """A rule of an adopter's own that fails on what was read: after one finding, or at once."""

    paths = ("visit_date",)

    def __init__(self, *, at_once: bool):
        self._at_once = at_once

    def reasons(self, kind, data, *, today, code_table):
        if self._at_once:
            raise ValueError(f"cannot use {data.visit_date}")
        return self._one_then_fail(data)

    def _one_then_fail(self, data):
        yield START_AFTER_END.about("visit_date")
        raise ValueError(f"cannot use {data.visit_date}")


@pytest.mark.parametrize("at_once", [True, False], ids=["when called", "while it yields"])
def test_a_rule_that_raises_becomes_an_error_naming_the_kind_and_the_rule_only(at_once):
    read = _Invented(visit_date=date(2031, 12, 13))
    with pytest.raises(MedstructError) as caught:
        run_checks(invented(_Careless(at_once=at_once)), read, today=TODAY, code_table=None)
    assert str(caught.value) == "the rule _Careless of the kind invented raised an error"
    # What the rule raised held a value read from the page; nothing of it is kept.
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert "2031" not in repr(caught.value)


def test_a_kind_whose_rule_names_a_path_it_lacks_is_refused():
    with pytest.raises(ValueError, match="invented.*valid_until"):
        invented(StartNotAfterEnd("valid_from", "valid_until"))


def test_a_rule_on_two_fields_needs_them_in_one_object():
    with pytest.raises(ValueError, match="services.start.*period.end"):
        StartNotAfterEnd("services.start", "period.end")
    with pytest.raises(ValueError, match="number"):
        NpiWhenLabelled("provider.number", "number_label")


class _Span(Extracted):
    start: Date = None
    end: Date = None


class _CodeLine(Extracted):
    code: Text = None
    start: Date = None


class _Plan(Extracted):
    period: _Span | None = None
    spans: list[_Span] = Field(default_factory=list)
    lines: list[_CodeLine] = Field(default_factory=list)


def plan(rule):
    a_date = FieldSpec("date", note="a date.")
    fields = {
        "period.start": a_date,
        "period.end": a_date,
        "spans.start": a_date,
        "spans.end": a_date,
        "lines.code": FieldSpec("code", True, note="the code."),
        "lines.start": a_date,
    }
    lists = {"spans": "one item per span.", "lines": "one item per line."}
    return Kind("plan", "an invented plan.", _Plan, fields, lists, reading="A plan.", rules=(rule,))


def test_a_code_rule_whose_period_sits_inside_a_list_is_refused_when_the_kind_is_built():
    # The period is read as one value. A list may hold many, and the first would decide.
    refused = (
        "plan: the rule CodeInTable reads spans.start as one value, so it cannot be in the "
        "list spans; the rule CodeInTable reads spans.end as one value"
    )
    with pytest.raises(ValueError, match=refused):
        plan(CodeInTable("lines.code", period_start="spans.start", period_end="spans.end"))
    # A period in an object outside any list, and a line's own date beside its code, build.
    built = plan(
        CodeInTable(
            "lines.code", "lines.start", period_start="period.start", period_end="period.end"
        )
    )
    assert built.rules[0].paths == ("lines.code", "lines.start", "period.start", "period.end")


def test_the_built_in_fields_name_the_checks_they_get():
    named = {
        (k.name, path): spec.check
        for k in GENERAL.kinds
        for path, spec in k.fields.items()
        if spec.check
    }
    assert named == {
        ("authorization", "member.birth_date"): "birth_date",
        ("authorization", "diagnoses.code"): "diagnosis_code",
        ("referral", "patient.birth_date"): "birth_date",
        ("referral", "coverages.subscriber_birth_date"): "birth_date",
        ("referral", "diagnoses.code"): "diagnosis_code",
        ("referral", "referring_provider.npi"): "npi",
        ("face_sheet", "patient.birth_date"): "birth_date",
        ("face_sheet", "coverages.subscriber_birth_date"): "birth_date",
    }


def test_the_built_in_kinds_list_their_rules():
    assert AUTH.rules == (
        StartNotAfterEnd("authorized_period.start", "authorized_period.end"),
        StartNotAfterEnd("requested_period.start", "requested_period.end"),
        StartNotAfterEnd("services.start", "services.end"),
        NpiWhenLabelled("requesting_provider.number", "requesting_provider.number_label"),
        NpiWhenLabelled("servicing_provider.number", "servicing_provider.number_label"),
        CodeInTable(
            "services.code",
            "services.start",
            "services.end",
            "authorized_period.start",
            "authorized_period.end",
        ),
    )
    assert REFERRAL.rules == (
        StartNotAfterEnd("valid_from", "valid_to"),
        StartNotAfterEnd("coverages.effective_from", "coverages.effective_to"),
    )
    assert FACE_SHEET.rules == (
        StartNotAfterEnd("coverages.effective_from", "coverages.effective_to"),
    )


# The code table.


def test_a_code_rule_without_dates_checks_each_code_on_today():
    rule = CodeInTable("services.code")
    assert rule.paths == ("services.code",)
    data, _, _ = to_document_data(
        AUTH,
        reading(
            entry("services.code", 1, "0373T"),
            entry("services.start", 1, "06/01/2026"),
            entry("services.code", 2, "97153"),
        ),
        today=TODAY,
        paths=paths_for(AUTH),
    )
    flagged = list(rule.reasons(AUTH, data, today=date(2027, 2, 1), code_table=ABA_CODES))
    assert [r.field for r in flagged] == ["services.1.code"]
    assert list(rule.reasons(AUTH, data, today=TODAY, code_table=ABA_CODES)) == []


def test_without_a_code_table_no_billing_code_is_checked():
    assert check(AUTH, entry("services.code", 1, "97180"), code_table=None) == []
    assert check(AUTH, entry("services.code", 1, "D0120"), code_table=None) == []


def test_the_billing_code_rule_asks_the_table_it_is_given():
    dental = CodeTable({"D0120": ((date(2020, 1, 1), None),)})
    assert check(AUTH, entry("services.code", 1, "D0120"), code_table=dental) == []
    flagged = check(AUTH, entry("services.code", 1, "97153"), code_table=dental)
    assert [r.code for r in flagged] == ["code_not_listed"]


def test_a_code_table_reads_a_csv_of_codes_and_their_dates():
    table = CodeTable.from_csv(
        "code,valid_from,valid_to\nD0120,2020-01-01,\nd0140,,2021-12-31\nD0140,2023-01-01,\n"
    )
    assert table.lists("D0120", date(2020, 1, 1)) and not table.lists("D0120", date(2019, 12, 31))
    assert table.lists(" d0140 ", date(2021, 12, 31)) and table.lists("D0140", date(2023, 1, 1))
    assert not table.lists("D0140", date(2022, 6, 1)) and not table.lists("D9999", TODAY)


def test_a_code_table_cannot_be_changed():
    with pytest.raises(TypeError):
        ABA_CODES.periods["D0120"] = ((None, None),)


# The ICD-10-CM list.


def test_the_icd10cm_list_holds_every_code_of_both_years_as_written():
    codes = icd10cm_codes()
    assert isinstance(codes, frozenset) and len(codes) == 98_424
    assert {"F84", "F840", "F849", "Z0000", "A00", "Z9989"} <= codes
    assert "F846" not in codes and "F84.0" not in codes and "f840" not in codes


def test_the_icd10cm_list_is_read_once():
    assert icd10cm_codes() is icd10cm_codes()


# The ICD-9-CM list.


def test_the_icd9cm_list_holds_every_code_of_version_32_and_its_headers():
    codes = icd9cm_codes()
    assert isinstance(codes, frozenset) and len(codes) == 17_553
    assert {"29900", "V793", "E8490", "042", "V0381"} <= codes  # codes that can be billed
    assert {"299", "2990", "V79", "E849", "E000"} <= codes  # headers derived from them
    assert "E84" not in codes and "299.00" not in codes and "2995" not in codes


def test_the_icd9cm_list_is_read_once():
    assert icd9cm_codes() is icd9cm_codes()
