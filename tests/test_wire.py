# Tests for the wire format: the schemas the model answers in, and the conversion
# of its answer into a kind's typed data, with invented values only.
import json
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError, field_validator
from support.pdfs import make_pdf
from support.readings import entry, reading
from support.scripted import ScriptedModel
from support.sorting import sort_of

from medstruct import GENERAL, Extracted, FieldSpec, Kind, Reader, Specialty
from medstruct.errors import MedstructError
from medstruct.fieldnames import field_path, spec_path
from medstruct.kinds import paths_for
from medstruct.kinds.base import Text
from medstruct.result import Reason
from medstruct.wire import (
    Entry,
    GroupCount,
    Reading,
    parse_date,
    placed_entries,
    read_schema,
    sort_schema,
    tidy,
    to_document_data,
)

kind = GENERAL.kind
SORT_SCHEMA = sort_schema([k.name for k in GENERAL.kinds])
TODAY = date(2026, 11, 16)
AUTH = kind("authorization")
MISFIT = Reason(code="fits_no_field", reason="an entry in the reading fits no field")
COUNT_AND_ITEMS = "the list's count and its items differ"
EMPTY_ITEM = "an item of the list is empty"
EMPTY_SERVICE = Reason(code="empty_item", field="services", reason=EMPTY_ITEM, critical=True)


def doubts(reasons, name):
    """The sentences of the reasons that name this field, in order."""
    return [reason.reason for reason in reasons if reason.field == name]


def convert(*entries, k=AUTH):
    return to_document_data(
        k, Reading(entries=list(entries), groups=[]), today=TODAY, paths=paths_for(k)
    )


# The brief's tests.


def test_the_read_schema_has_no_unions_and_one_fixed_shape():
    schema = read_schema(AUTH, paths=paths_for(AUTH))
    item = schema["properties"]["fields"]["items"]
    assert set(item["required"]) == {
        "path",
        "item",
        "value",
        "page",
        "handwritten",
        "sure",
        "status",
    }
    assert item["properties"]["path"]["enum"] == paths_for(AUTH)
    text = json.dumps(schema)
    assert "anyOf" not in text and '"null"' not in text
    assert schema["properties"]["groups"]["items"]["properties"]["path"]["enum"] == list(
        AUTH.groups
    )


def test_the_sort_schema_names_the_kinds_it_is_given_in_their_order():
    part = sort_schema(["memo", "other"])["properties"]["pages"]["items"]["properties"]["parts"]
    assert part["items"]["properties"]["kind"]["enum"] == ["memo", "other"]


def test_entries_become_typed_data():
    reading = Reading(
        entries=[
            entry("member.name", 0, "ORTIZ, MAYA"),
            entry("authorized_period.start", 0, "12/01/2026"),
            entry("services.code", 1, "97153"),
            entry("services.total_quantity", 1, "3,120"),
            entry("decision", 0, "Partly Approved"),
        ],
        groups=[GroupCount(path="services", count=1)],
    )
    data, fields, reasons = to_document_data(AUTH, reading, today=TODAY, paths=paths_for(AUTH))
    assert data.authorized_period.start == date(2026, 12, 1)
    assert data.services[0].total_quantity == 3120
    assert data.decision == "partly_approved"
    assert fields["authorized_period.start"].printed == "12/01/2026"
    assert fields["services.1.code"].page == 1 and fields["member.name"].printed is None
    assert reasons == []


def test_a_two_digit_year_is_read_as_a_recent_one():
    data, fields, reasons = to_document_data(
        AUTH,
        Reading(entries=[entry("notice_date", 0, "3/14/21")], groups=[]),
        today=TODAY,
        paths=paths_for(AUTH),
    )
    assert data.notice_date == date(2021, 3, 14) and fields["notice_date"].printed == "3/14/21"
    assert reasons == []


def test_a_date_that_is_not_a_date_stays_as_printed_and_is_flagged():
    data, fields, reasons = to_document_data(
        AUTH,
        Reading(
            entries=[entry("authorized_period.end", 0, "the earlier of discharge or 6 months")],
            groups=[],
        ),
        today=TODAY,
        paths=paths_for(AUTH),
    )
    assert data.authorized_period is None
    assert fields["authorized_period.end"].printed == "the earlier of discharge or 6 months"
    assert reasons == [
        Reason(
            code="not_converted",
            field="authorized_period.end",
            reason="could not be read as a date",
            critical=True,
        )
    ]


def test_blank_and_unreadable_entries():
    data, fields, _ = to_document_data(
        AUTH,
        Reading(
            entries=[
                entry("member.id", 0, "", status="blank"),
                entry("member.name", 0, "", status="illegible"),
            ],
            groups=[],
        ),
        today=TODAY,
        paths=paths_for(AUTH),
    )
    # A blank field is not noted; an illegible one is, as there and not made out.
    assert data.member is None and "member.id" not in fields
    assert fields["member.name"].illegible


def test_an_unsure_read_is_a_reason_on_the_field():
    _, fields, reasons = to_document_data(
        AUTH,
        Reading(entries=[entry("member.id", 0, "W1234S6789", sure=False)], groups=[]),
        today=TODAY,
        paths=paths_for(AUTH),
    )
    assert not fields["member.id"].illegible
    assert reasons == [
        Reason(code="model_unsure", field="member.id", reason="the model is unsure", critical=True)
    ]


def test_field_paths():
    assert field_path("member.id", 0) == "member.id"
    assert field_path("coverages.member_id", 1) == "coverages.1.member_id"


def test_a_fields_name_gives_back_its_path():
    assert spec_path("member.id") == "member.id"
    assert spec_path("coverages.12.member_id") == "coverages.member_id"
    assert spec_path("services") == "services"


# The wire models.


def test_a_reading_takes_the_wire_key_and_the_attribute_name():
    wire = Reading.model_validate(
        {
            "fields": [
                {
                    "path": "member.id",
                    "item": 0,
                    "value": "Q0000Z",
                    "page": 2,
                    "handwritten": False,
                    "sure": True,
                    "status": "read",
                }
            ],
            "groups": [{"path": "services", "count": 0}],
        }
    )
    built = Reading(
        entries=[entry("member.id", 0, "Q0000Z", 2)], groups=[GroupCount(path="services", count=0)]
    )
    assert wire == built and wire.entries[0].page == 2


def test_an_entry_prints_no_value():
    one = entry("member.name", 0, "QUILLFEATHER, ZED")
    reading = Reading(entries=[one], groups=[])
    for text in (repr(one), str(one), repr(reading), str(reading)):
        assert "QUILLFEATHER" not in text
    assert one.value == "QUILLFEATHER, ZED"


def test_a_wire_validation_error_holds_no_input():
    with pytest.raises(ValidationError) as caught:
        Entry(
            path="member.id",
            item="Quillfeather",
            value="x",
            page=1,
            handwritten=False,
            sure=True,
            status="read",
        )
    assert "Quillfeather" not in str(caught.value)


def test_a_reading_validation_error_holds_no_input():
    with pytest.raises(ValidationError) as caught:
        Reading.model_validate({"fields": [{"path": "Quillfeather"}], "groups": "Quillfeather"})
    assert "Quillfeather" not in str(caught.value) and "Quillfeather" not in repr(caught.value)


# The schemas.


def _objects(schema):
    """Every object schema inside a schema."""
    found = [schema] if schema.get("type") == "object" else []
    for prop in schema.get("properties", {}).values():
        found += _objects(prop)
    if "items" in schema:
        found += _objects(schema["items"])
    return found


@pytest.mark.parametrize("schema", [SORT_SCHEMA, read_schema(AUTH, paths=paths_for(AUTH))])
def test_every_object_is_closed_and_requires_every_property(schema):
    objects = _objects(schema)
    assert objects
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert obj["required"] == list(obj["properties"])
        assert all("description" not in prop for prop in obj["properties"].values())


def test_the_sort_schema_shape():
    page = SORT_SCHEMA["properties"]["pages"]["items"]
    assert page["properties"]["page"] == {"type": "integer"}
    assert page["properties"]["turn"] == {"type": "integer", "enum": [0, 90, 180, 270]}
    assert page["properties"]["blank"] == {"type": "boolean"}
    part = page["properties"]["parts"]["items"]["properties"]
    assert list(part) == ["kind", "starts_document", "title", "summary"]
    assert part["title"] == {"type": "string"} and part["starts_document"] == {"type": "boolean"}


def test_the_read_schema_takes_the_paths_it_is_given():
    paths = paths_for(kind("referral"), read_ssn=False)
    schema = read_schema(kind("referral"), paths=paths)
    item = schema["properties"]["fields"]["items"]["properties"]
    assert item["path"]["enum"] == paths
    assert "coverages.subscriber_ssn" not in json.dumps(schema)
    assert item["status"] == {"type": "string", "enum": ["read", "blank", "illegible"]}
    assert item["item"] == {"type": "integer"}
    count = schema["properties"]["groups"]["items"]["properties"]["count"]
    assert count == {"type": "integer"}


# Nested objects and lists.


def test_an_object_outside_a_list_is_built_only_when_an_entry_under_it_holds_a_value():
    # Blank, illegible, not converted, and no entry at all: none holds a value, so each
    # object is null. An empty object has one shape.
    data, _, _ = convert(
        entry("member.id", 0, "", status="blank"),
        entry("total.unit", 0, "", status="illegible"),
        entry("authorized_period.end", 0, "not a date"),
    )
    assert (data.member, data.total, data.authorized_period, data.facility) == (None,) * 4
    data, _, _ = convert(
        entry("member.id", 0, "Q0000Z"), entry("member.name", 0, "", status="blank")
    )
    assert data.member.id == "Q0000Z" and data.member.name is None


def test_a_row_of_a_list_is_built_for_an_entry_without_a_value_as_before():
    data, _, _ = convert(entry("services.code", 1, "", status="blank"))
    assert len(data.services) == 1 and data.services[0].code is None


def test_a_list_is_as_long_as_its_highest_item_number():
    data, fields, _ = convert(
        entry("services.code", 3, "", status="blank"),
        entry("services.code", 1, "97151"),
        entry("diagnoses.code", 2, "", status="illegible"),
    )
    assert len(data.services) == 3 and len(data.diagnoses) == 2
    assert data.services[0].code == "97151"
    assert data.services[1].code is None and data.services[2].code is None
    assert data.identifiers == []
    assert fields["diagnoses.2.code"].illegible


# Entries that cannot be placed.


def test_entries_that_fit_no_field_are_left_out_with_one_reason():
    data, fields, reasons = convert(
        entry("member.shoe_size", 0, "9"),
        entry("services.code", 0, "97153"),
        entry("services.code", -2, "97153"),
        entry("member.id", 0, "Q0000Z"),
    )
    assert reasons == [MISFIT]
    assert data.services == [] and list(fields) == ["member.id"]
    assert data.member.id == "Q0000Z"


def test_an_item_number_outside_a_list_is_read_as_zero():
    data, fields, reasons = convert(entry("member.id", 4, "Q0000Z"))
    assert data.member.id == "Q0000Z" and list(fields) == ["member.id"] and reasons == []


# Status.


def test_a_read_entry_with_only_spaces_is_blank():
    data, fields, reasons = convert(entry("member.id", 0, "   "))
    assert data.member is None and fields == {} and reasons == []


def test_the_value_of_a_blank_or_illegible_entry_is_ignored():
    data, fields, reasons = convert(
        entry("member.id", 0, "Q0000Z", status="blank"),
        entry("notice_date", 0, "not a date", status="illegible"),
    )
    assert data.member is None and data.notice_date is None and reasons == []
    assert fields["notice_date"].illegible and fields["notice_date"].printed is None


def test_page_and_handwriting_are_kept():
    _, fields, _ = convert(entry("member.id", 0, "Q0000Z", 4, handwritten=True))
    assert fields["member.id"].page == 4 and fields["member.id"].handwritten


# Two entries for one place.

TWICE = "read twice in one answer with different values"


def test_two_different_values_keep_the_first_and_flag_it():
    data, fields, reasons = convert(
        entry("member.id", 0, "Q0000Z", 2), entry("member.id", 0, "Q0000X", 3)
    )
    assert data.member.id == "Q0000Z"
    assert fields["member.id"].page == 2
    assert reasons == [Reason(code="read_twice", field="member.id", reason=TWICE, critical=True)]


def test_a_blank_first_entry_that_disagrees_gets_a_field_info():
    data, fields, reasons = convert(
        entry("member.id", 0, "", 2, status="blank"), entry("member.id", 0, "Q0000Z", 3)
    )
    assert data.member is None
    assert fields["member.id"].page == 2 and doubts(reasons, "member.id") == [TWICE]


def test_two_statuses_disagree():
    _, fields, reasons = convert(
        entry("notice_date", 0, "", status="illegible"), entry("notice_date", 0, "", status="blank")
    )
    assert fields["notice_date"].illegible
    assert doubts(reasons, "notice_date") == [TWICE]


def test_two_entries_that_agree_are_one():
    data, fields, reasons = convert(
        entry("notice_date", 0, "12/01/2026"),
        entry("notice_date", 0, "2026-12-01", 2),
        entry("services.code", 1, "97153"),
        entry("services.code", 1, " 97153 "),
    )
    assert data.notice_date == date(2026, 12, 1)
    # The first entry is the one noted, and nothing is in doubt.
    assert fields["notice_date"].page == 1 and reasons == []


@pytest.mark.parametrize("unsure_first", [True, False], ids=["first unsure", "second unsure"])
def test_two_entries_that_agree_are_unsure_when_either_is(unsure_first):
    _, fields, reasons = convert(
        entry("member.id", 0, "Q0000Z", sure=not unsure_first),
        entry("member.id", 0, "Q0000Z", 2, sure=unsure_first),
    )
    assert fields["member.id"].page == 1
    assert doubts(reasons, "member.id") == ["the model is unsure"]


def test_three_different_values_say_so_once():
    _, _, reasons = convert(
        entry("member.id", 0, "A"), entry("member.id", 0, "B"), entry("member.id", 0, "C")
    )
    assert doubts(reasons, "member.id") == [TWICE]


def test_an_item_number_above_the_number_of_entries_fits_no_field():
    data, fields, reasons = convert(
        entry("services.code", 2_000_000, "97153"),
        entry("diagnoses.code", 3, "F84.0"),
        entry("member.id", 0, "Q0000Z"),
    )
    assert data.services == [] and len(data.diagnoses) == 3
    assert list(fields) == ["diagnoses.3.code", "member.id"]
    assert reasons == [Reason(code="empty_item", field="diagnoses", reason=EMPTY_ITEM), MISFIT]


def test_items_up_to_the_number_of_entries_still_build_rows():
    data, _, reasons = convert(
        entry("services.code", 1, "97151"),
        entry("services.code", 3, "97153"),
        entry("member.id", 0, "Q0000Z"),
    )
    assert [s.code for s in data.services] == ["97151", None, "97153"]
    assert reasons == [EMPTY_SERVICE]


def test_the_same_path_in_two_items_is_two_places():
    data, fields, _ = convert(
        entry("services.code", 1, "97151"), entry("services.code", 2, "97153")
    )
    assert [s.code for s in data.services] == ["97151", "97153"]
    assert list(fields) == ["services.1.code", "services.2.code"]


# Numbers.


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("3,120", 3120),
        ("40", 40),
        (" 7 ", 7),
        ("1,234.50", Decimal("1234.50")),
        ("1,234,567", 1234567),
        ("0.25", Decimal("0.25")),
    ],
)
def test_numbers(text, value):
    data, _, reasons = convert(entry("total.quantity", 0, text))
    assert data.total.quantity == value and type(data.total.quantity) is type(value)
    assert reasons == []


@pytest.mark.parametrize(
    "text",
    [
        "40 hours",
        "-5",
        "+5",
        "1_000",
        "1.2.3",
        "1e3",
        "½",
        "٣",
        "NaN",
        "Infinity",
        ".",
        "1,5",
        "12,00",
        "1,0000",
        ",100",
        "100,",
        "1,,000",
        "1234,567",
        "1.234,5",
        "9" * 5000,
    ],
)
def test_text_that_is_not_a_number(text):
    data, fields, reasons = convert(entry("total.quantity", 0, text))
    assert data.total is None
    assert fields["total.quantity"].printed == text
    assert reasons == [
        Reason(
            code="not_converted",
            field="total.quantity",
            reason="could not be read as a number",
            critical=True,
        )
    ]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("$1,150.00", Decimal("1150.00")),
        ("$ 40", 40),
        ("\u20ac12.5", Decimal("12.5")),
        ("\u00a31,000", 1000),
        (" $7 ", 7),
    ],
    ids=["dollars", "a space after the sign", "euros", "pounds", "spaces around"],
)
def test_a_number_may_begin_with_one_currency_sign_which_is_set_aside(text, value):
    data, fields, reasons = convert(entry("total.quantity", 0, text))
    assert data.total.quantity == value and type(data.total.quantity) is type(value)
    assert reasons == []
    # The text stays as printed beside the number.
    assert fields["total.quantity"].printed == text
    assert tidy(text, "number") == tidy(str(value), "number")


@pytest.mark.parametrize("text", ["$$5", "$", "5$", "USD 5", "$-5", "$ ", "$ \u20ac5", "#5"])
def test_a_currency_sign_anywhere_else_is_not_a_number(text):
    data, _, reasons = convert(entry("total.quantity", 0, text))
    assert data.total is None and [reason.code for reason in reasons] == ["not_converted"]


def test_a_reason_for_a_field_that_is_not_critical_is_not_critical():
    _, _, reasons = convert(entry("member.birth_date", 0, "soon"))
    assert reasons == [
        Reason(
            code="not_converted", field="member.birth_date", reason="could not be read as a date"
        )
    ]


def test_a_failed_item_field_is_named_with_its_item():
    _, fields, reasons = convert(
        entry("services.code", 1, "97151"), entry("services.approved_quantity", 2, "lots")
    )
    assert len(reasons) == 1 and reasons[0].field == "services.2.approved_quantity"
    assert fields["services.2.approved_quantity"].printed == "lots"


# Dates.


@pytest.mark.parametrize(
    "text",
    [
        "12/01/2026",
        "12/1/2026",
        "12/1/26",
        "12/01/26",
        "2026-12-01",
        "December 1, 2026",
        "Tuesday, December 1, 2026",
        "Dec 01 2026",
        "DECEMBER 1, 2026",
        "dec 01 2026",
        "Dec 1 2026",
    ],
)
def test_the_date_forms(text):
    assert parse_date(text, today=TODAY) == date(2026, 12, 1)


@pytest.mark.parametrize(
    "text",
    [
        "02/30/2026",
        "13/01/2026",
        "2026-2-1",
        "12-01-2026",
        "1 December 2026",
        "Sept 01 2026",
        "Xyz 01 2026",
        "December 1 2026",
        "Monday, December 1, 2026",
        "Tues, December 1, 2026",
        "12/01/226",
        "12/01/2026 10:00",
        "",
        "١٢/٠١/٢٠٢٦",
    ],
)
def test_text_that_is_not_one_of_the_date_forms(text):
    assert parse_date(text, today=TODAY) is None


@pytest.mark.parametrize(
    ("text", "year"),
    [("1/1/27", 2027), ("1/1/28", 1928), ("12/31/27", 2027), ("1/1/00", 2000), ("1/1/26", 2026)],
)
def test_a_two_digit_year_is_at_most_a_year_after_today(text, year):
    assert parse_date(text, today=TODAY).year == year


def test_the_two_digit_year_rule_moves_with_today():
    assert parse_date("1/1/28", today=date(2027, 1, 1)) == date(2028, 1, 1)


def test_an_impossible_date_is_flagged():
    data, fields, reasons = convert(entry("notice_date", 0, "02/30/2026"))
    assert data.notice_date is None and fields["notice_date"].printed == "02/30/2026"
    assert (reasons[0].code, reasons[0].reason) == ("not_converted", "could not be read as a date")


# Choices and text.


@pytest.mark.parametrize("text", ["partly-approved", "PARTLY_APPROVED", " Partly Approved "])
def test_choices(text):
    data, fields, _ = convert(entry("decision", 0, text))
    assert data.decision == "partly_approved" and fields["decision"].printed == text


def test_a_choice_that_matches_nothing():
    data, fields, reasons = convert(entry("decision", 0, "Maybe"))
    assert data.decision is None and fields["decision"].printed == "Maybe"
    assert reasons == [
        Reason(
            code="not_converted",
            field="decision",
            reason="could not be read as a choice",
            critical=True,
        )
    ]


def test_printed_is_set_only_when_tidying_changed_the_text():
    _, fields, _ = convert(
        entry("decision", 0, "approved"),
        entry("member.id", 0, "  Q0000Z "),
        entry("member.name", 0, "QUILL, ZED"),
        entry("notice_date", 0, "2026-12-01"),
        entry("total.quantity", 0, "1.50"),
        entry("services.total_quantity", 1, "1,000"),
    )
    assert fields["decision"].printed is None
    assert fields["member.id"].printed == "  Q0000Z "
    assert fields["member.name"].printed is None
    assert fields["notice_date"].printed is None
    assert fields["total.quantity"].printed is None
    assert fields["services.1.total_quantity"].printed == "1,000"


# Reasons and safety.


def test_an_unsure_value_that_is_not_converted_gives_both_reasons():
    _, _, reasons = convert(entry("notice_date", 0, "soon", sure=False))
    assert doubts(reasons, "notice_date") == ["could not be read as a date", "the model is unsure"]


def test_bad_values_in_every_kind_never_raise():
    for name in ("authorization", "referral", "face_sheet"):
        k = kind(name)
        entries = [entry(path, 1, "ZZ-not-a-value-ZZ") for path in paths_for(k)]
        data, fields, reasons = convert(*entries, k=k)
        assert isinstance(data, k.model) and len(fields) == len(entries)
        for text in (repr(data), str(data), repr(fields), str(reasons)):
            assert "ZZ-not-a-value-ZZ" not in text


def test_a_kind_without_a_model_has_no_document_data():
    with pytest.raises(ValueError, match="cover_sheet has no model"):
        to_document_data(
            kind("cover_sheet"),
            Reading(entries=[], groups=[]),
            today=TODAY,
            paths=paths_for(kind("cover_sheet")),
        )


# A reading checked against itself.


def counted(*entries, groups):
    return to_document_data(
        AUTH,
        Reading(entries=list(entries), groups=[GroupCount(path=p, count=c) for p, c in groups]),
        today=TODAY,
        paths=paths_for(AUTH),
    )


def test_a_count_that_differs_from_the_rows_built_is_a_reason_on_the_list():
    data, _, reasons = counted(
        entry("services.code", 1, "97151"),
        entry("services.code", 2, "97153"),
        groups=[("services", 4)],
    )
    assert len(data.services) == 2
    assert reasons == [
        Reason(
            code="count_and_items_differ", field="services", reason=COUNT_AND_ITEMS, critical=True
        )
    ]


def test_a_count_of_a_list_with_no_critical_field_is_not_critical():
    _, _, reasons = to_document_data(
        kind("referral"),
        Reading(
            entries=[entry("diagnoses.code", 1, "F84.0")],
            groups=[GroupCount(path="diagnoses", count=2)],
        ),
        today=TODAY,
        paths=paths_for(kind("referral")),
    )
    assert reasons == [
        Reason(
            code="count_and_items_differ", field="diagnoses", reason=COUNT_AND_ITEMS, critical=False
        )
    ]


def test_a_count_that_matches_its_rows_is_no_reason():
    _, _, reasons = counted(
        entry("services.code", 1, "97151"),
        entry("services.code", 2, "97153"),
        groups=[("services", 2), ("diagnoses", 0)],
    )
    assert reasons == []


def test_a_list_counted_with_rows_and_left_without_entries_is_a_reason():
    data, _, reasons = counted(entry("member.id", 0, "Q0000Z"), groups=[("services", 1)])
    assert data.services == []
    assert reasons == [
        Reason(
            code="count_and_items_differ", field="services", reason=COUNT_AND_ITEMS, critical=True
        )
    ]


def test_a_row_with_nothing_read_in_it_stays_and_is_a_reason_once_per_list():
    data, _, reasons = counted(
        entry("services.code", 1, "97151"),
        entry("services.code", 3, "", status="blank"),
        entry("services.description", 4, "", status="blank"),
        entry("member.id", 0, "Q0000Z"),
        groups=[("services", 4)],
    )
    assert [s.code for s in data.services] == ["97151", None, None, None]
    assert reasons == [EMPTY_SERVICE]


def test_a_row_with_only_illegible_entries_is_not_empty():
    data, fields, reasons = counted(
        entry("services.code", 1, "97151"),
        entry("services.code", 2, "", status="illegible"),
        entry("services.description", 2, "", status="blank"),
        groups=[("services", 2)],
    )
    assert len(data.services) == 2 and fields["services.2.code"].illegible
    assert reasons == []


def test_a_row_with_one_value_read_is_not_empty():
    _, _, reasons = counted(
        entry("services.code", 1, "", status="blank"),
        entry("services.description", 1, "Therapy"),
        groups=[("services", 1)],
    )
    assert reasons == []


# Only the paths that were asked for are placed.


def test_an_entry_for_a_path_not_asked_for_fits_no_field():
    referral = kind("referral")
    data, fields, reasons = to_document_data(
        referral,
        Reading(
            entries=[
                entry("coverages.member_id", 1, "M1"),
                entry("coverages.subscriber_ssn", 1, "000-00-0000"),
            ],
            groups=[GroupCount(path="coverages", count=1)],
        ),
        today=TODAY,
        paths=paths_for(referral, read_ssn=False),
    )
    assert data.coverages[0].subscriber_ssn is None
    assert list(fields) == ["coverages.1.member_id"]
    assert reasons == [MISFIT]


def test_every_path_of_the_kind_is_asked_for_by_default():
    referral = kind("referral")
    data, _, reasons = to_document_data(
        referral,
        Reading(entries=[entry("coverages.subscriber_ssn", 1, "000-00-0000")], groups=[]),
        today=TODAY,
        paths=paths_for(referral),
    )
    assert data.coverages[0].subscriber_ssn == "000-00-0000" and reasons == []


def test_placed_entries_place_only_the_paths_asked_for():
    reading = Reading(
        entries=[entry("member.id", 0, "Q0000Z"), entry("payer", 0, "Invented Health")],
        groups=[],
    )
    places, misfit = placed_entries(AUTH, reading, paths=["member.id"])
    assert list(places) == [("member.id", 0)] and misfit


def test_a_list_is_critical_only_for_the_critical_paths_asked_for():
    _, _, reasons = to_document_data(
        AUTH,
        Reading(entries=[], groups=[GroupCount(path="services", count=1)]),
        today=TODAY,
        paths=["services.description"],
    )
    assert reasons == [
        Reason(
            code="count_and_items_differ", field="services", reason=COUNT_AND_ITEMS, critical=False
        )
    ]


# A two-digit year far in the past.

CENTURY = "a two-digit year could be another century"


def test_a_two_digit_year_placed_far_back_keeps_its_date_and_is_a_reason():
    data, _, reasons = convert(entry("notice_date", 0, "1/1/28"))
    assert data.notice_date == date(1928, 1, 1)
    assert reasons == [Reason(code="century_in_doubt", field="notice_date", reason=CENTURY)]


@pytest.mark.parametrize(
    ("text", "doubtful"),
    [("11/16/46", True), ("11/17/46", False), ("1/1/1928", False), ("1928-01-01", False)],
    ids=["eighty years back", "a day less", "four digits", "iso"],
)
def test_only_a_two_digit_year_eighty_or_more_years_back_is_a_reason(text, doubtful):
    _, _, reasons = convert(entry("member.birth_date", 0, text))
    assert [reason.code for reason in reasons] == (["century_in_doubt"] if doubtful else [])


# Doubt kept.


def test_a_blank_entry_marked_unsure_is_noted_with_its_reason_and_no_value():
    data, fields, reasons = convert(entry("member.id", 0, "", 3, sure=False, status="blank"))
    assert data.member is None
    assert doubts(reasons, "member.id") == ["the model is unsure"]
    assert fields["member.id"].page == 3 and not fields["member.id"].illegible


def test_two_entries_that_disagree_are_unsure_when_either_is():
    _, _, reasons = convert(
        entry("member.id", 0, "Q0000Z"), entry("member.id", 0, "Q0000X", 2, sure=False)
    )
    # Two different doubts give two reasons.
    assert doubts(reasons, "member.id") == ["the model is unsure", TWICE]


# A model of an adopter's own that refuses what was read.


class _Refusing(Extracted):
    secret: Text = None

    @field_validator("secret")
    @classmethod
    def _never(cls, value):
        raise ValueError(f"refused {value}")


REFUSING = Kind(
    "refusing",
    "an invented page.",
    _Refusing,
    {"secret": FieldSpec("text", note="the words.")},
    {},
    reading="An invented page.",
)


class _RefusingWithTypeError(Extracted):
    secret: Text = None

    @field_validator("secret")
    @classmethod
    def _never(cls, value):
        # pydantic wraps only ValueError and AssertionError; this one passes through it.
        raise TypeError(f"refused {value}")


@pytest.mark.parametrize(
    "model", [_Refusing, _RefusingWithTypeError], ids=["ValueError", "TypeError"]
)
def test_a_model_that_refuses_the_data_read_raises_the_librarys_error_and_holds_no_value(model):
    refusing = Kind(
        "refusing",
        "an invented page.",
        model,
        {"secret": FieldSpec("text", note="the words.")},
        {},
        reading="An invented page.",
    )
    with pytest.raises(MedstructError) as caught:
        to_document_data(
            refusing,
            reading(entry("secret", 0, "ZZ-ortiz-ZZ")),
            today=TODAY,
            paths=paths_for(refusing),
        )
    assert str(caught.value) == "the data read for a refusing does not fit its model"
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert "ZZ-ortiz-ZZ" not in repr(caught.value)


def test_the_reader_passes_on_the_refusal_without_the_value():
    clinic = Specialty("clinic", "an invented clinic", (REFUSING, GENERAL.kind("other")))
    page = {"path": "secret", "item": 0, "value": "ZZ-ortiz-ZZ", "page": 1}
    page |= {"handwritten": False, "sure": True, "status": "read"}
    model = ScriptedModel([sort_of([("refusing", True)]), {"fields": [page], "groups": []}])
    with pytest.raises(MedstructError) as caught:
        Reader(model, specialty=clinic, verifiers=[]).read(make_pdf([(425, 550)]))
    assert "ZZ-ortiz-ZZ" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
