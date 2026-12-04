# Tests for the result types: the JSON shape, full output of data, and safe printing.
# They use invented values only.
import json
import pprint

import pytest
from pydantic import BaseModel, ValidationError
from support.results import file_result

import medstruct
import medstruct.result
from medstruct import Document, FileResult
from medstruct.pages import HEADER_BAND, INK_DARKER_BY, MOST_INK_ON_A_BLANK_PAGE
from medstruct.result import (
    FieldInfo,
    OtherRead,
    PageInfo,
    Reason,
    Source,
    Step,
    Usage,
)


class Tiny(BaseModel):
    last_name: str


def test_result_json_has_the_agreed_shape():
    result = file_result(
        [
            Document(
                kind="other",
                pages=[1],
                summary="A page.",
                needs_review=[
                    Reason(code="no_format", reason="no format for this kind of document")
                ],
                confidence="unread",
            )
        ],
        usage=Usage(requests=1, input_tokens=10, output_tokens=5),
    )
    body = json.loads(result.to_json())
    assert list(body) == [
        "schema_version",
        "source",
        "setup",
        "started_at",
        "seconds",
        "pages",
        "documents",
        "disposition",
        "needs_review",
        "steps",
        "usage",
    ]
    assert body["schema_version"] == "2.1"
    assert body["disposition"] == "unknown"
    assert list(body["source"]) == ["id", "sha256", "size", "media_type", "pages"]
    assert list(body["setup"]) == [
        "library",
        "specialty",
        "models",
        "effort",
        "read_ssn",
        "digest",
    ]
    assert list(body["documents"][0])[-4:] == [
        "needs_review",
        "steps",
        "verified_by",
        "confidence",
    ]
    assert body["documents"][0]["needs_review"] == [
        {
            "code": "no_format",
            "field": None,
            "reason": "no format for this kind of document",
            "critical": False,
        }
    ]


def test_data_of_any_kind_is_written_in_full():
    document = Document(
        kind="referral", pages=[2], data=Tiny(last_name="Ortiz"), confidence="single"
    )
    assert json.loads(file_result([document]).to_json())["documents"][0]["data"] == {
        "last_name": "Ortiz"
    }


def test_printing_a_result_shows_no_values():
    document = Document(
        kind="referral",
        pages=[2],
        data=Tiny(last_name="Ortiz"),
        fields={"last_name": FieldInfo(page=2, confidence="single", printed="ORTIZ")},
        confidence="single",
    )
    result = file_result([document], source_id="Ortiz referral.pdf")
    for text in (repr(result), str(result), repr(document), str(document), repr(result.source)):
        assert "Ortiz" not in text and "ORTIZ" not in text
    assert "referral" in repr(result)


def test_a_results_disposition_is_printed_and_kept_when_read_back():
    junk = Document(kind="junk", pages=[1], confidence="unread")
    result = file_result([junk])
    assert result.disposition == "spam"
    assert "disposition='spam'" in repr(result)
    assert ("disposition", "spam") in list(result.__repr_args__())
    assert FileResult.model_validate_json(result.to_json()).disposition == "spam"


def test_a_disposition_is_one_of_four_words():
    with pytest.raises(ValidationError):
        FileResult.model_validate({**file_result([]).model_dump(), "disposition": "ham"})


def test_the_disposition_says_its_rules_and_that_it_rests_on_the_sort_alone():
    description = FileResult.model_fields["disposition"].description
    assert all(word in description for word in ("spam", "unknown", "mixed", "documents"))
    assert "sort alone" in description and "no second read" in description
    assert "page_fits_no_document" in description and "blank_page_has_marks" in description


def test_usage_adds_up():
    assert Usage(requests=1, input_tokens=2, output_tokens=3) + Usage(requests=1) == Usage(
        requests=2, input_tokens=2, output_tokens=3
    )


def test_field_info_prints_no_value():
    other = OtherRead(step=3, status="read", value="ORTEZ, ANA")
    info = FieldInfo(page=3, confidence="doubtful", printed="ORTIZ, ANA", other_reads=[other])
    for text in (repr(info), str(info), repr(other), str(other)):
        assert "ORTIZ" not in text and "ORTEZ" not in text
    assert "page=3" in repr(info) and "step=3" in repr(other)
    assert info.printed == "ORTIZ, ANA" and info.other_reads[0].value == "ORTEZ, ANA"


def test_pretty_printers_show_no_values():
    document = Document(
        kind="referral",
        pages=[2],
        title="Referral for Ana Ortiz",
        summary="Ortiz referral.",
        data=Tiny(last_name="Ortiz"),
        confidence="single",
    )
    result = file_result([document])
    # Rich and devtools print a pydantic model from its __repr_args__.
    for shown in (document, result):
        assert "Ortiz" not in repr(list(shown.__repr_args__()))
        assert "Ortiz" not in repr(list(shown.__rich_repr__()))
        assert "Ortiz" not in "".join(str(part) for part in shown.__pretty__(repr))
    assert "referral" in repr(list(result.__repr_args__()))


def test_the_package_exports_every_type_a_result_holds():
    names = ["Document", "FileResult", "FieldInfo", "Reason", "Usage", "Source", "Setup"]
    names += ["Models", "PageInfo", "Step", "OtherRead"]
    for name in names:
        assert getattr(medstruct, name) is getattr(medstruct.result, name)
        assert name in medstruct.__all__


def test_every_property_of_the_published_schema_says_what_it_holds():
    schema = FileResult.model_json_schema(mode="serialization")
    found = [("FileResult", schema)] + list(schema["$defs"].items())
    assert {"Source", "Setup", "Models", "PageInfo", "Step", "OtherRead", "FieldInfo"} <= {
        name for name, _ in found
    }
    for owner, part in found:
        for name, property_schema in part.get("properties", {}).items():
            assert property_schema.get("description"), f"{owner}.{name}"


# The caller's two rules.

NEEDS = {
    "clean": [],
    "a field reason": [Reason(code="model_unsure", field="payer", reason="the model is unsure")],
    "a critical field reason": [
        Reason(code="cannot_be_read", field="member.id", reason="cannot be read", critical=True)
    ],
    "a reason without a field": [Reason(code="unparsed", reason="the reading could not be parsed")],
}


def test_the_strict_rule_needs_a_person_for_any_reason():
    for name, reasons in NEEDS.items():
        document = Document(
            kind="authorization", pages=[1], needs_review=reasons, confidence="unread"
        )
        assert document.needs_a_person() is bool(reasons), name
        assert document.needs_a_person(strict=True) is bool(reasons), name


def test_the_looser_rule_needs_a_person_for_a_critical_reason_or_one_without_a_field():
    expected = {
        "clean": False,
        "a field reason": False,
        "a critical field reason": True,
        "a reason without a field": True,
    }
    for name, reasons in NEEDS.items():
        document = Document(
            kind="authorization", pages=[1], needs_review=reasons, confidence="unread"
        )
        assert document.needs_a_person(strict=False) is expected[name], name


def test_a_document_of_kind_other_needs_a_person_under_both_rules():
    other = Document(
        kind="other",
        pages=[1],
        needs_review=[Reason(code="no_format", reason="no format for this kind of document")],
        confidence="unread",
    )
    assert other.needs_a_person() and other.needs_a_person(strict=False)


def test_the_descriptions_state_the_rules():
    critical = Reason.model_fields["critical"].description
    assert "never critical" in critical and "needs_a_person" in critical
    assert "needs_a_person" in Document.model_fields["needs_review"].description
    confidence = FieldInfo.model_fields["confidence"].description
    assert all(word in confidence for word in ("confirmed", "single", "doubtful", "illegible"))
    assert "names the field or its list" in confidence


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (Reason, {"reason": ["ORTIZ, ANA"]}),
        (FieldInfo, {"page": "ORTIZ, ANA"}),
        (OtherRead, {"step": 1, "status": "ORTIZ, ANA"}),
        (Source, {"sha256": ["ORTIZ, ANA"]}),
        (Step, {"model": ["ORTIZ, ANA"]}),
        (Usage, {"requests": "ORTIZ, ANA"}),
        (Document, {"kind": "referral", "pages": ["ORTIZ, ANA"]}),
        (FileResult, {"pages": "ORTIZ, ANA", "documents": [], "usage": {}}),
    ],
    ids=["Reason", "FieldInfo", "OtherRead", "Source", "Step", "Usage", "Document", "FileResult"],
)
def test_a_validation_error_from_a_result_type_holds_no_input(model, data):
    with pytest.raises(ValidationError) as caught:
        model.model_validate(data)
    assert "ORTIZ" not in str(caught.value) and "ORTIZ" not in repr(caught.value)


# The caller's rules for a whole file.

FIELD_REASON = Reason(code="model_unsure", field="payer", reason="the model is unsure")
CRITICAL_REASON = Reason(
    code="cannot_be_read", field="member.id", reason="cannot be read", critical=True
)
FILE_REASON = Reason(code="page_fits_no_document", reason="page 3 fits no document")


def reasoned(file_reasons=(), *document_reasons):
    documents = [
        Document(kind="authorization", pages=[n], needs_review=list(reasons), confidence="unread")
        for n, reasons in enumerate(document_reasons, start=1)
    ]
    return file_result(documents, needs_review=file_reasons)


def test_a_clean_file_needs_no_person_under_either_rule():
    clean = reasoned((), [], [])
    assert not clean.needs_a_person() and not clean.needs_a_person(strict=False)


def test_a_reason_on_the_file_itself_needs_a_person_under_both_rules():
    whole = reasoned([FILE_REASON], [])
    assert whole.needs_a_person() and whole.needs_a_person(strict=False)
    assert reasoned(
        [Reason(code="no_document", reason="the file holds no document")]
    ).needs_a_person(strict=False)


def test_a_file_needs_a_person_when_any_document_does_under_the_same_rule():
    one_field_reason = reasoned((), [], [FIELD_REASON])
    assert one_field_reason.needs_a_person()
    assert not one_field_reason.needs_a_person(strict=False)
    one_critical = reasoned((), [], [CRITICAL_REASON])
    assert one_critical.needs_a_person() and one_critical.needs_a_person(strict=False)


def test_the_file_says_its_reasons_concern_every_document():
    assert "every document" in FileResult.model_fields["needs_review"].description
    assert "every document" in " ".join(FileResult.needs_a_person.__doc__.split())


def test_data_read_back_from_json_prints_no_value_yet_acts_as_the_dict_it_is():
    document = Document(
        kind="referral",
        pages=[2],
        data=Tiny(last_name="ZQXVALUE Ortiz"),
        confidence="single",
    )
    text = file_result([document]).to_json()
    again = FileResult.model_validate_json(text)
    data = again.documents[0].data
    shown = [repr(data), str(data), f"{data}", pprint.pformat(data), repr(again.documents[0])]
    shown += [repr(list(data.__rich_repr__())), "".join(str(p) for p in data.__pretty__(repr))]
    assert all("ZQXVALUE" not in text for text in shown)
    assert repr(data) == "Data(1 of 1 fields filled)"
    assert data == {"last_name": "ZQXVALUE Ortiz"} and data["last_name"] == "ZQXVALUE Ortiz"
    assert again.to_json() == text


class Line(BaseModel):
    code: str | None = None
    fee: str | None = None


class Plan(BaseModel):
    member: Line | None = None
    lines: list[Line] = []


def test_every_object_and_list_item_inside_read_back_data_prints_no_value():
    document = Document(
        kind="referral",
        pages=[2],
        data=Plan(member=Line(code="ZQXVALUE 1"), lines=[Line(code="ZQXVALUE 2", fee="9")]),
        confidence="single",
    )
    text = file_result([document]).to_json()
    data = FileResult.model_validate_json(text).documents[0].data
    member, lines = data["member"], data["lines"]
    shown = [repr(member), str(member), f"{member}", pprint.pformat(member)]
    shown += [repr(lines), str(lines), pprint.pformat(lines), repr(lines[0]), f"{lines[0]}"]
    shown += [repr(data), pprint.pformat(data), repr(list(data.values()))]
    assert all("ZQXVALUE" not in text for text in shown)
    assert repr(member) == "Data(1 of 2 fields filled)"
    assert repr(lines) == "[Data(2 of 2 fields filled)]"
    # Each still acts as the dict it is.
    assert member == {"code": "ZQXVALUE 1", "fee": None} and lines[0]["code"] == "ZQXVALUE 2"
    assert FileResult.model_validate_json(text).to_json() == text


def test_seconds_are_kept_to_the_millisecond_however_a_result_is_built():
    step = Step(
        id=1,
        action="sort",
        model="invented",
        document=None,
        pages=[1],
        outcome="answered",
        decline_category=None,
        input_tokens=1,
        output_tokens=1,
        started=2.0004999,
        seconds=0.0000147919636,
        request_id=None,
    )
    assert step.seconds == 0.0 and '"seconds":0.0' in step.model_dump_json()
    assert step.started == 2.0 and '"started":2.0' in step.model_dump_json()
    result = file_result([]).model_copy(update={"steps": [step]})
    again = FileResult.model_validate({**result.model_dump(), "seconds": 1.2345678})
    assert again.seconds == 1.235
    assert FileResult.model_validate_json(again.to_json()) == again
    for model in (Step, FileResult):
        assert "millisecond" in model.model_fields["seconds"].description
    assert "millisecond" in Step.model_fields["started"].description


def test_a_pages_ink_is_kept_to_five_decimal_places_however_a_result_is_built():
    page = PageInfo(
        number=1, width=850, height=1100, sha256="2" * 64, turn=0, blank=True, ink=0.000518349
    )
    assert page.ink == 0.00052 and '"ink":0.00052' in page.model_dump_json()
    assert PageInfo.model_validate_json(page.model_dump_json()) == page


def test_the_ink_description_quotes_the_numbers_the_check_uses():
    description = PageInfo.model_fields["ink"].description
    numbers = [f"{HEADER_BAND:.0%}", f"{INK_DARKER_BY} levels", f"over {MOST_INK_ON_A_BLANK_PAGE}"]
    assert all(number in description for number in numbers)
