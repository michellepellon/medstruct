# Tests for comparing the first read of a document's critical fields with any number of
# verifying reads, with invented values only.
from datetime import date

import pytest
from support.readings import complete, entry, reading

from medstruct import GENERAL
from medstruct.compare import Other, compare_readings
from medstruct.kinds import critical_paths, paths_for
from medstruct.result import Reason
from medstruct.wire import tidy, to_document_data

kind = GENERAL.kind
AUTH = kind("authorization")
CRITICAL = critical_paths(AUTH)
# Most tests ask the readings for the one field they are about, since a reading is held to
# everything it is asked.
ID = ["member.id"]
DISAGREE = "the reads disagree"
COUNTS_DIFFER = "the reads found a different number of items"


def compare_two(kind, first, second, *, paths):
    """One verifying read: each field it differs on, with what it read ("" for nothing), and
    the reasons."""
    found = compare_readings(kind, first, [second], paths=paths)
    others = {name: other.value or "" for name, (other,) in found.others.items()}
    return others, found.reasons


# The brief's tests.


def test_reads_that_differ_only_in_case_and_spacing_agree():
    assert tidy("w1234 s6789", "id") == tidy("W1234S6789", "id")
    assert tidy("12/01/2026", "date") == tidy("2026-12-01", "date")
    assert tidy("3,120", "number") == tidy("3120", "number")
    assert tidy("Ortiz,  Maya", "name") == tidy("ORTIZ MAYA", "name")


def test_a_disagreement_is_reported_with_the_other_read():
    others, reasons = compare_two(
        AUTH,
        reading(entry("member.id", 0, "W1234S6789")),
        reading(entry("member.id", 0, "W1234S6189")),
        paths=ID,
    )
    assert others == {"member.id": "W1234S6189"}
    assert reasons == [
        Reason(code="reads_disagree", field="member.id", reason="the reads disagree", critical=True)
    ]


def test_a_value_found_by_one_read_only_is_a_disagreement():
    others, reasons = compare_two(
        AUTH,
        reading(entry("member.id", 0, "W1234S6789")),
        reading(entry("member.id", 0, "", status="blank")),
        paths=ID,
    )
    assert others == {"member.id": ""} and len(reasons) == 1


def test_a_notice_with_no_decision_and_no_number_is_not_flagged_for_being_blank():
    blank = reading(
        entry("decision", 0, "", status="blank"), entry("member.id", 0, "", status="blank")
    )
    assert compare_two(AUTH, blank, blank, paths=["decision", "member.id"]) == ({}, [])


def test_a_different_number_of_service_lines_is_one_reason_of_its_own():
    first = reading(
        entry("services.code", 1, "97153"),
        entry("services.code", 2, "97155"),
        groups=[("services", 2)],
    )
    second = reading(entry("services.code", 1, "97153"), groups=[("services", 1)])
    others, reasons = compare_two(AUTH, first, second, paths=["services.code"])
    assert reasons == [
        Reason(
            code="item_counts_differ",
            field="services",
            reason="the reads found a different number of items",
            critical=True,
        )
    ]
    assert others == {}


def test_list_items_are_compared_one_by_one():
    first = reading(
        entry("services.approved_quantity", 1, "120"),
        entry("services.approved_quantity", 2, "16"),
        groups=[("services", 2)],
    )
    second = reading(
        entry("services.approved_quantity", 1, "120"),
        entry("services.approved_quantity", 2, "18"),
        groups=[("services", 2)],
    )
    others, reasons = compare_two(AUTH, first, second, paths=["services.approved_quantity"])
    assert others == {"services.2.approved_quantity": "18"}
    assert [reason.field for reason in reasons] == ["services.2.approved_quantity"]


# tidy, by field type.


def test_tidy_keeps_only_letters_and_digits_of_an_id_a_code_and_an_ssn():
    assert tidy(" w12-34.s6 ", "id") == "W1234S6"
    assert tidy("h0032", "code") == "H0032"
    assert tidy("000-00-0000", "ssn") == "000000000"


def test_tidy_keeps_digits_of_a_phone_without_a_leading_one():
    assert tidy("1 (303) 555-0101", "phone") == tidy("303.555.0101", "phone") == "3035550101"


def test_tidy_keeps_a_date_it_cannot_read_with_spaces_collapsed():
    assert tidy("  sometime   next week ", "date") == "sometime next week"


def test_tidy_reads_a_two_digit_year_the_same_way_on_both_sides():
    assert tidy("12/01/26", "date") == tidy("2026-12-01", "date")


def test_tidy_lowers_text_and_drops_its_punctuation():
    assert tidy("  Units  per Week. ", "text") == "units per week"


# Which entries count: the same ones to_document_data places.


def test_entries_that_fit_no_field_are_not_compared():
    first = reading(
        entry("member.id", 0, "W1"),
        entry("services.code", 0, "97153"),  # a list path without an item number
        entry("services.code", 9, "97155"),  # an item number above the number of entries
        entry("no_such.path", 0, "x"),
        groups=[("services", 0)],
    )
    second = reading(entry("member.id", 0, "W1"), groups=[("services", 0)])
    assert compare_two(AUTH, first, second, paths=["member.id", "services.code"]) == ({}, [])


def test_a_read_entry_with_only_spaces_counts_as_no_value():
    first = reading(entry("member.id", 0, "   "))
    blank = reading(entry("member.id", 0, "", status="blank"))
    assert compare_two(AUTH, first, blank, paths=ID) == ({}, [])


def test_an_illegible_entry_counts_as_no_value():
    others, reasons = compare_two(
        AUTH,
        reading(entry("member.id", 0, "W1")),
        reading(entry("member.id", 0, "W1", status="illegible")),
        paths=ID,
    )
    assert others == {"member.id": ""}
    assert [r.code for r in reasons] == ["reads_disagree"]


def test_of_two_entries_for_one_place_the_first_is_compared():
    # The first read's own two values are its doubt, given where it is converted (wire.py);
    # the verifying read's two values are a doubt of their own.
    first = reading(entry("member.id", 0, "W1"), entry("member.id", 0, "W2"))
    second = reading(entry("member.id", 0, "W1"), entry("member.id", 0, "W3"))
    others, reasons = compare_two(AUTH, first, second, paths=ID)
    assert others == {} and [r.code for r in reasons] == ["read_twice"]


def test_the_mapping_holds_the_second_read_trimmed():
    others, _ = compare_two(
        AUTH,
        reading(entry("member.id", 0, "W1")),
        reading(entry("member.id", 0, "  W2 ")),
        paths=ID,
    )
    assert others == {"member.id": "W2"}


def test_a_value_only_the_second_read_found_is_a_disagreement():
    blank = reading(entry("member.id", 0, "", status="blank"))
    others, reasons = compare_two(AUTH, blank, reading(entry("member.id", 0, "W2")), paths=ID)
    assert others == {"member.id": "W2"}
    assert reasons == [
        Reason(code="reads_disagree", field="member.id", reason=DISAGREE, critical=True)
    ]


def test_only_the_given_paths_are_compared():
    first = reading(entry("member.id", 0, "W1"), entry("payer", 0, "Invented Health"))
    second = reading(entry("member.id", 0, "W1"), entry("payer", 0, "Other Health"))
    others, reasons = compare_two(AUTH, first, second, paths=ID)
    # The verifying read was not asked for the payer, so its entry fits no field.
    assert others == {} and [r.code for r in reasons] == ["fits_no_field"]


# Item counts.


def test_counts_are_compared_only_for_groups_that_hold_a_given_path():
    first = reading(
        entry("member.id", 0, "W1"),
        entry("diagnoses.code", 1, "F84.0"),
        entry("diagnoses.code", 2, "F80.9"),
        groups=[("diagnoses", 2)],
    )
    second = reading(entry("member.id", 0, "W1"))
    assert compare_two(AUTH, first, second, paths=ID) == ({}, [])


def test_a_count_with_no_groups_entry_is_the_highest_item_number():
    first = reading(entry("services.code", 1, "97153"), entry("services.code", 2, "97155"))
    second = reading(
        entry("services.code", 1, "97153"),
        entry("services.code", 2, "97156"),
        groups=[("services", 2)],
    )
    others, reasons = compare_two(AUTH, first, second, paths=["services.code"])
    assert others == {"services.2.code": "97156"}
    # The list was compared on the count the items give; its own count is still owed.
    assert [(r.code, r.field) for r in reasons] == [
        ("reads_disagree", "services.2.code"),
        ("not_reported", "services"),
    ]


def test_a_huge_count_from_the_model_is_never_looped_over():
    huge = 2_000_000_000
    first = reading(entry("services.code", 1, "97153"), groups=[("services", huge)])
    second = reading(entry("services.code", 1, "97155"), groups=[("services", huge)])
    others, reasons = compare_two(AUTH, first, second, paths=["services.code"])
    assert others == {"services.1.code": "97155"}
    # Nor is each item of the count walked to see what was left out.
    assert [(r.code, r.field) for r in reasons] == [("reads_disagree", "services.1.code")]

    one = reading(groups=[("services", 1)])
    _, reasons = compare_two(AUTH, first, one, paths=["services.code"])
    assert reasons == [
        Reason(code="item_counts_differ", field="services", reason=COUNTS_DIFFER, critical=True)
    ]


def test_a_group_whose_counts_differ_is_not_compared_but_others_are():
    first = reading(
        entry("member.id", 0, "W1"),
        entry("services.code", 1, "97153"),
        groups=[("services", 1)],
    )
    second = reading(
        entry("member.id", 0, "W2"),
        entry("services.code", 1, "97155"),
        groups=[("services", 2)],
    )
    others, reasons = compare_two(AUTH, first, second, paths=["member.id", "services.code"])
    assert others == {"member.id": "W2"}
    assert sorted(r.field for r in reasons) == ["member.id", "services"]


def test_a_kind_with_several_lists_compares_each_list_on_its_own():
    first = reading(
        entry("identifiers.value", 1, "A-1"),
        entry("services.code", 1, "97153"),
        groups=[("identifiers", 1), ("services", 1)],
    )
    second = reading(
        entry("identifiers.value", 1, "A-2"),
        entry("services.code", 1, "97153"),
        entry("services.code", 2, "97155"),
        groups=[("identifiers", 1), ("services", 2)],
    )
    paths = ["identifiers.value", "services.code"]
    others, reasons = compare_two(AUTH, first, second, paths=paths)
    assert [(r.code, r.field) for r in reasons] == [
        ("item_counts_differ", "services"),
        ("reads_disagree", "identifiers.1.value"),
    ]
    assert others == {"identifiers.1.value": "A-2"}


def test_tidy_reads_a_choice_the_way_wire_matches_one():
    assert tidy("Partly Approved", "choice") == tidy("partly_approved", "choice")
    assert tidy(" partly-approved ", "choice") == tidy("partly_approved", "choice")


def test_a_decision_spelled_two_ways_is_not_a_disagreement():
    first = reading(entry("decision", 0, "partly_approved"))
    second = reading(entry("decision", 0, "Partly Approved"))
    assert compare_two(AUTH, first, second, paths=["decision"]) == ({}, [])


def test_punctuation_between_digits_keeps_them_apart():
    assert tidy("3-5 days/week", "text") != tidy("35 days/week", "text")
    one_line = [("services", 1)]
    first = reading(entry("services.frequency", 1, "1.5 hours per day"), groups=one_line)
    second = reading(entry("services.frequency", 1, "15 hours per day"), groups=one_line)
    others, reasons = compare_two(AUTH, first, second, paths=["services.frequency"])
    assert others == {"services.1.frequency": "15 hours per day"}
    assert [r.code for r in reasons] == ["reads_disagree"]


def test_numbers_are_compared_as_wire_reads_them():
    assert tidy("3,120", "number") == tidy("3120", "number")
    assert tidy("1,5", "number") != tidy("15", "number")
    assert tidy("1.50", "number") == tidy("1.5", "number")
    assert tidy(" 100.0 ", "number") == tidy("100", "number")
    assert tidy("1,5", "number") == "1,5"


# Any number of verifying reads.


def test_with_no_verifying_read_nothing_is_compared():
    found = compare_readings(AUTH, reading(entry("member.id", 0, "W1")), [], paths=ID)
    assert (found.reasons, found.others, found.illegible, found.pages) == ([], {}, set(), {})


def test_every_verifying_read_must_agree_and_each_one_that_differs_is_kept():
    first = reading(entry("member.id", 0, "W1", 2), entry("decision", 0, "approved"))
    agrees = reading(entry("member.id", 0, "w1"), entry("decision", 0, "Approved"))
    differs = reading(entry("member.id", 0, "W7", 3), entry("decision", 0, "approved"))
    blank = reading(entry("member.id", 0, "", status="illegible"), entry("decision", 0, "approved"))
    found = compare_readings(AUTH, first, [agrees, differs, blank], paths=["decision", "member.id"])
    assert found.others == {
        "member.id": [Other(1, "read", "W7"), Other(2, "illegible", None)],
    }
    assert found.reasons == [
        Reason(code="reads_disagree", field="member.id", reason=DISAGREE, critical=True)
    ]
    # The first read's page, where it had the field.
    assert found.pages == {"member.id": 2}


def test_a_verifying_read_without_the_field_is_a_blank_read():
    found = compare_readings(AUTH, reading(entry("member.id", 0, "W1")), [reading()], paths=ID)
    assert found.others == {"member.id": [Other(0, "blank", None)]}


def test_a_count_that_differs_in_any_verifying_read_is_one_reason():
    first = reading(entry("services.code", 1, "97153"), groups=[("services", 1)])
    same = reading(entry("services.code", 1, "97153"), groups=[("services", 1)])
    more = reading(groups=[("services", 2)])
    found = compare_readings(AUTH, first, [same, more, more], paths=["services.code"])
    assert found.reasons == [
        Reason(code="item_counts_differ", field="services", reason=COUNTS_DIFFER, critical=True)
    ]
    assert found.others == {}


# What a verifying read says of its own doubt.


def test_a_verifying_read_unsure_of_a_value_all_agree_on_gives_its_doubt():
    first = reading(entry("member.id", 0, "W1", 2))
    unsure = reading(entry("member.id", 0, "W1", 3, sure=False))
    found = compare_readings(AUTH, first, [reading(entry("member.id", 0, "W1")), unsure], paths=ID)
    assert found.reasons == [
        Reason(code="model_unsure", field="member.id", reason="the model is unsure", critical=True)
    ]
    assert found.pages == {"member.id": 3}


def test_an_unsure_entry_after_the_counting_one_counts():
    first = reading(entry("member.id", 0, "W1"))
    second = reading(entry("member.id", 0, "W1"), entry("member.id", 0, "W1", 2, sure=False))
    assert [r.code for r in compare_readings(AUTH, first, [second], paths=ID).reasons] == [
        "model_unsure"
    ]


def test_a_field_a_verifying_read_finds_illegible_where_no_read_has_a_value_is_illegible():
    first = reading(entry("member.id", 0, "", status="blank"))
    second = reading(entry("member.id", 0, "", 3, status="illegible"))
    found = compare_readings(AUTH, first, [first, second], paths=ID)
    assert found.illegible == {"member.id"} and found.pages == {"member.id": 3}
    assert found.reasons == []


def test_a_verifying_reads_doubt_on_a_field_the_reads_disagree_on_is_a_reason_too():
    first = reading(entry("member.id", 0, "W1"))
    second = reading(entry("member.id", 0, "W2", sure=False))
    found = compare_readings(AUTH, first, [second], paths=ID)
    assert [(r.code, r.field) for r in found.reasons] == [
        ("reads_disagree", "member.id"),
        ("model_unsure", "member.id"),
    ]


def test_a_verifying_reads_doubt_in_a_list_whose_counts_differ_adds_nothing():
    first = reading(groups=[("services", 0)])
    second = reading(
        entry("services.code", 1, "", status="illegible"),
        entry("services.approved_quantity", 1, "40", sure=False),
        groups=[("services", 1)],
    )
    paths = ["services.code", "services.approved_quantity"]
    found = compare_readings(AUTH, first, [second], paths=paths)
    assert [r.code for r in found.reasons] == ["item_counts_differ"]
    assert found.illegible == set()


def test_an_entry_of_a_verifying_read_that_fits_no_field_is_a_reason():
    first = reading(entry("member.id", 0, "W1"))
    second = reading(entry("member.id", 0, "W1"), entry("member.shoe_size", 0, "9"))
    found = compare_readings(AUTH, first, [second], paths=ID)
    assert found.reasons == [
        Reason(code="fits_no_field", reason="an entry in the reading fits no field")
    ]


def test_printing_another_read_leaves_out_its_value():
    other = Other(0, "read", "W7")
    assert "W7" not in repr(other) and other.value == "W7"


# A mark between two digits is part of the number.


def test_a_mark_between_two_digits_of_a_text_is_kept_so_numbers_stay_apart():
    forms = ["1.5 hours per day", "1-5 hours per day", "1 5 hours per day", "1,5 hours per day"]
    assert len({tidy(form, "text") for form in forms}) == len(forms)
    assert tidy("3/4", "text") != tidy("3 4", "text") != tidy("3.4", "text")
    assert tidy("10:30", "text") != tidy("10 30", "text") != tidy("1030", "text")


def test_any_other_mark_in_a_text_is_still_a_space():
    assert tidy("Ortiz, Maya", "name") == tidy("Ortiz Maya", "name")
    assert tidy("Units per Week.", "text") == tidy("units per week", "text")
    assert tidy("Speech-language therapy", "text") == tidy("speech language therapy", "text")
    assert tidy("3 days/week", "text") == tidy("3 days week", "text")


def test_a_verifier_that_reads_a_point_as_a_hyphen_disagrees():
    one_line = [("services", 1)]
    first = reading(entry("services.frequency", 1, "1.5 hours per day"), groups=one_line)
    second = reading(entry("services.frequency", 1, "1-5 hours per day"), groups=one_line)
    others, reasons = compare_two(AUTH, first, second, paths=["services.frequency"])
    assert others == {"services.1.frequency": "1-5 hours per day"}
    assert [r.code for r in reasons] == ["reads_disagree"]


def test_a_verifier_that_gives_a_field_twice_with_two_values_has_read_it_twice():
    first = reading(entry("member.id", 0, "W1"))
    twice = reading(entry("member.id", 0, "W1"), entry("member.id", 0, "W2"))
    found = compare_readings(AUTH, first, [twice], paths=ID)
    assert found.reasons == [
        Reason(
            code="read_twice",
            field="member.id",
            reason="read twice in one answer with different values",
            critical=True,
        )
    ]
    assert found.others == {}


def test_a_verifier_that_gives_a_field_twice_alike_has_not():
    first = reading(entry("member.id", 0, "W1"))
    twice = reading(entry("member.id", 0, "W1"), entry("member.id", 0, " w1 "))
    assert compare_readings(AUTH, first, [twice], paths=ID).reasons == []


# What every reading must report: a missing entry is not a blank one.

NOT_REPORTED = "a read did not report it"


def codes(found):
    return [(reason.code, reason.field) for reason in found.reasons]


def test_a_field_no_reading_reports_is_not_reported_once_however_many_left_it_out():
    found = compare_readings(AUTH, reading(), [reading(), reading()], paths=["member.id"])
    assert found.reasons == [
        Reason(code="not_reported", field="member.id", reason=NOT_REPORTED, critical=True)
    ]
    assert (found.others, found.pages) == ({}, {})


def test_a_reading_that_leaves_out_a_field_another_reports_blank_has_not_confirmed_it():
    blank = reading(entry("member.id", 0, "", 3, status="blank"))
    found = compare_readings(AUTH, blank, [reading()], paths=["member.id"])
    assert codes(found) == [("not_reported", "member.id")]
    # The field is noted on the page of the reading that did report it.
    assert found.pages == {"member.id": 3} and found.others == {}


def test_a_value_one_reading_has_and_another_leaves_out_disagrees_and_is_not_reported():
    first = reading(entry("member.id", 0, "W1", 2))
    found = compare_readings(AUTH, first, [reading()], paths=["member.id"])
    assert codes(found) == [("reads_disagree", "member.id"), ("not_reported", "member.id")]
    assert all(reason.critical for reason in found.reasons)


def test_the_first_reading_must_report_every_field_with_no_verifying_reading_too():
    first = reading(entry("member.id", 0, "W1"))
    found = compare_readings(AUTH, first, [], paths=["decision", "member.id", "member.name"])
    assert codes(found) == [("not_reported", "decision"), ("not_reported", "member.name")]


def test_a_list_a_reading_gives_no_count_for_is_named_itself():
    counted = reading(entry("services.code", 1, "97153"), groups=[("services", 1)])
    uncounted = reading(entry("services.code", 1, "97153"))
    for first, second in ((counted, uncounted), (uncounted, counted), (uncounted, uncounted)):
        found = compare_readings(AUTH, first, [second], paths=["services.code"])
        assert found.reasons == [
            Reason(code="not_reported", field="services", reason=NOT_REPORTED, critical=True)
        ]


def test_each_item_a_reading_counts_needs_an_entry_for_every_path_of_its_list():
    paths = ["services.code", "services.status"]
    whole = reading(
        entry("services.code", 1, "97153"),
        entry("services.status", 1, "Approved"),
        entry("services.code", 2, "97155"),
        entry("services.status", 2, "", status="blank"),
        groups=[("services", 2)],
    )
    short = reading(
        entry("services.code", 1, "97153"),
        entry("services.status", 1, "Approved"),
        groups=[("services", 2)],
    )
    found = compare_readings(AUTH, whole, [short], paths=paths)
    assert codes(found) == [
        ("reads_disagree", "services.2.code"),
        ("not_reported", "services.2.code"),
        ("not_reported", "services.2.status"),
    ]


def test_a_list_every_reading_counts_as_empty_needs_no_entry():
    empty = reading(groups=[("services", 0)])
    assert compare_readings(AUTH, empty, [empty], paths=["services.code"]).reasons == []


def test_a_list_whose_counts_differ_is_not_checked_for_what_is_left_out():
    first = reading(entry("services.code", 1, "97153"), groups=[("services", 1)])
    # Two items and no count: skipped for its count, the list is not also named for that.
    second = reading(entry("services.code", 1, "97153"), entry("services.code", 2, "97155"))
    found = compare_readings(AUTH, first, [second], paths=["services.code", "member.id"])
    assert codes(found) == [("item_counts_differ", "services"), ("not_reported", "member.id")]


def test_a_reading_completed_as_the_instructions_ask_leaves_nothing_out():
    first = complete(AUTH, reading(entry("member.id", 0, "W1"), entry("services.code", 1, "97153")))
    assert compare_readings(AUTH, first, [first], paths=CRITICAL).reasons == []
    # Left as they were scripted, the same readings report a fraction of what they were asked.
    bare = reading(entry("member.id", 0, "W1"), entry("services.code", 1, "97153"))
    left_out = [
        field for code, field in codes(compare_readings(AUTH, bare, [bare], paths=CRITICAL))
    ]
    assert left_out[:3] == ["decision", "identifiers", "member.name"]
    assert "services" in left_out and "services.1.status" in left_out


# Marks beside digits in a text: dashes, spaces around a mark, and a mark that opens a number.


def test_every_dash_in_a_text_counts_as_one_hyphen():
    # A hyphen, an en dash, an em dash, a figure dash and a minus sign.
    forms = ["1-5 visits", "1–5 visits", "1—5 visits", "1‒5 visits", "1−5 visits"]
    assert {tidy(form, "text") for form in forms} == {"1-5 visits"}


def test_spaces_around_a_mark_between_two_digits_are_dropped():
    assert tidy("1 - 5 visits", "text") == tidy("1-5 visits", "text") == "1-5 visits"
    assert tidy("1 – 5 visits", "text") == tidy("1-5 visits", "text")
    assert tidy("10 : 30", "text") == tidy("10:30", "text")
    assert tidy("3 /4", "text") == tidy("3/ 4", "text") == tidy("3/4", "text")
    # The mark still keeps the two numbers apart, and another mark is another value.
    assert tidy("1 - 5", "text") != tidy("1 5", "text")
    assert tidy("1 - 5", "text") != tidy("1 . 5", "text")


def test_a_point_or_a_hyphen_that_opens_a_number_is_kept():
    assert tidy(".5 hours", "text") != tidy("5 hours", "text")
    assert tidy("-5", "text") != tidy("5", "text")
    assert tidy("up to .5 hours", "text") != tidy("up to 5 hours", "text")
    assert tidy("−5 degrees", "text") == tidy("-5 degrees", "text") == "-5 degrees"
    assert tidy(".5 hours", "text") == tidy(" .5  Hours ", "text") == ".5 hours"


def test_a_mark_that_opens_no_number_is_still_a_space():
    assert tidy("+1.5", "text") == tidy("1.5", "text")
    assert tidy("No. 5", "text") == tidy("no 5", "text")
    assert tidy("A-5", "text") == tidy("a 5", "text")
    assert tidy("- 5 units", "text") == tidy("5 units", "text")
    assert tidy("Units per Week.", "text") == tidy("units per week", "text")


def test_a_phone_number_written_two_ways_in_a_text_field_still_differs():
    assert tidy("(303) 555-0101", "text") != tidy("303-555-0101", "text")


def test_two_reads_of_a_range_spaced_two_ways_agree_and_a_lost_point_does_not():
    one_line = [("services", 1)]
    first = reading(entry("services.frequency", 1, "1 – 5 hours per day"), groups=one_line)
    second = reading(entry("services.frequency", 1, "1-5 hours per day"), groups=one_line)
    assert compare_two(AUTH, first, second, paths=["services.frequency"]) == ({}, [])
    first = reading(entry("services.frequency", 1, ".5 hours per day"), groups=one_line)
    second = reading(entry("services.frequency", 1, "5 hours per day"), groups=one_line)
    others, reasons = compare_two(AUTH, first, second, paths=["services.frequency"])
    assert others == {"services.1.frequency": "5 hours per day"}
    assert [r.code for r in reasons] == ["reads_disagree"]


# One rule for "read twice", whichever read gives a field twice.


@pytest.mark.parametrize(
    ("one", "two", "twice"),
    [
        (("read", "W1"), ("read", "W2"), True),
        (("read", "W1234S6789"), ("read", " w1234-s6789 "), False),
        (("read", "W1"), ("blank", ""), True),
        (("blank", ""), ("read", "W1"), True),
        (("blank", ""), ("illegible", ""), True),
        (("illegible", ""), ("blank", ""), True),
        (("blank", ""), ("blank", ""), False),
        (("illegible", ""), ("illegible", ""), False),
    ],
    ids=[
        "two values",
        "one value written two ways",
        "a value then blank",
        "blank then a value",
        "blank then illegible",
        "illegible then blank",
        "blank twice",
        "illegible twice",
    ],
)
def test_the_first_read_and_a_verifying_read_judge_two_entries_for_a_field_alike(one, two, twice):
    entries = [entry("member.id", 0, value, status=status) for status, value in (one, two)]
    expected = [("read_twice", "member.id")] if twice else []
    # Given by the first read, where its reading becomes data.
    _, _, reasons = to_document_data(
        AUTH, reading(*entries), today=date(2026, 11, 16), paths=paths_for(AUTH)
    )
    assert [(r.code, r.field) for r in reasons] == expected
    # Given by a verifying read, beside a first read that gave the counting entry once.
    found = compare_readings(AUTH, reading(entries[0]), [reading(*entries)], paths=ID)
    assert codes(found) == expected
