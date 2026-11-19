# Proof that an adopter can add a kind: an invented dental estimate, built from public
# pieces, sorted, read, checked and described like a built-in kind. All data is invented.
from decimal import Decimal

from pydantic import Field
from support.pdfs import make_pdf
from support.scripted import ScriptedModel, request_of
from support.sorting import sort_of

from medstruct import GENERAL, Extracted, FieldSpec, Kind, Reader, Reason, Specialty
from medstruct.codes import CodeTable
from medstruct.kinds import (
    CodeInTable,
    Date,
    Number,
    StartNotAfterEnd,
    Text,
    json_schema,
    paths_for,
)


class Procedure(Extracted):
    code: Text = None
    tooth: Text = None
    fee: Number = None


class Estimate(Extracted):
    patient_name: Text = None
    estimate_date: Date = None
    valid_until: Date = None
    dentist_npi: Text = None
    procedures: list[Procedure] = Field(default_factory=list)


DENTAL_ESTIMATE = Kind(
    "dental_estimate",
    "a dentist's estimate of the cost of planned treatment, line by line.",
    Estimate,
    {
        "patient_name": FieldSpec("name", True, note="the patient's name."),
        "estimate_date": FieldSpec("date", note="the date of the estimate."),
        "valid_until": FieldSpec("date", note="the last date the estimate holds."),
        "dentist_npi": FieldSpec("id", True, note="the dentist's NPI.", check="npi"),
        "procedures.code": FieldSpec("code", note="the procedure code."),
        "procedures.tooth": FieldSpec("text", note="the tooth number, as printed."),
        "procedures.fee": FieldSpec("number", note="the fee for the line."),
    },
    {"procedures": "one item per printed line of the treatment table."},
    reading="A dental estimate lists planned treatment and its cost, one line per procedure.",
    # The lines carry no dates of their own, so each code must be listed today.
    rules=(StartNotAfterEnd("estimate_date", "valid_until"), CodeInTable("procedures.code")),
)
DENTAL = Specialty(
    "dental",
    "a dental practice",
    (*GENERAL.kinds[:-1], DENTAL_ESTIMATE, GENERAL.kind("other")),
    code_table=CodeTable({"D0120": ((None, None),)}),
)


def answer(*triples, groups=()):
    """A reading answer: each (path, item, value) read on page 1."""
    return {
        "fields": [
            {
                "path": path,
                "item": item,
                "value": value,
                "page": 1,
                "handwritten": False,
                "sure": True,
                "status": "read",
            }
            for path, item, value in triples
        ],
        "groups": [{"path": path, "count": count} for path, count in groups],
    }


FIRST = answer(
    ("patient_name", 0, "JUNO TESTWELL"),
    ("estimate_date", 0, "03/02/2026"),
    ("valid_until", 0, "02/01/2026"),
    ("dentist_npi", 0, "1234567890"),
    ("procedures.code", 1, "D0120"),
    ("procedures.tooth", 1, "14"),
    ("procedures.fee", 1, "125.00"),
    ("procedures.code", 2, "D9999"),
    ("procedures.tooth", 2, "3"),
    groups=[("procedures", 2)],
)
SECOND = answer(("patient_name", 0, "JUNO TESTWELL"), ("dentist_npi", 0, "1234567890"))


def calls_of(model, request):
    return [call for call in model.calls if request_of(call) == request]


def read_one_estimate():
    model = ScriptedModel(
        {"sort": sort_of([("dental_estimate", True)]), "read": FIRST, "verify": SECOND}
    )
    pdf = make_pdf([(425, 550)], text="INVENTED SAMPLE - TREATMENT ESTIMATE")
    result = Reader(model, specialty=DENTAL).read(pdf)
    return model, result


def test_the_sorter_is_offered_the_added_kind():
    model, _ = read_one_estimate()
    (sort,) = calls_of(model, "sort")
    part = sort.schema["properties"]["pages"]["items"]["properties"]["parts"]["items"]
    assert "dental_estimate" in part["properties"]["kind"]["enum"]
    assert (
        "- dental_estimate: a dentist's estimate of the cost of planned treatment, line by line.\n"
        "- other: a document that fits none of the kinds above.\n"
    ) in sort.instructions
    assert "received by a dental practice" in sort.instructions


def test_the_reader_is_asked_for_the_added_kinds_fields():
    model, _ = read_one_estimate()
    (first,), (second,) = calls_of(model, "read"), calls_of(model, "verify")
    asked = first.schema["properties"]["fields"]["items"]["properties"]["path"]["enum"]
    assert asked == paths_for(DENTAL_ESTIMATE)
    assert DENTAL_ESTIMATE.reading in first.instructions
    assert "procedures.tooth (text): the tooth number, as printed." in first.instructions
    again = second.schema["properties"]["fields"]["items"]["properties"]["path"]["enum"]
    assert again == ["patient_name", "dentist_npi"]


def test_the_result_holds_the_added_kinds_data():
    _, result = read_one_estimate()
    (estimate,) = result.documents
    assert estimate.kind == "dental_estimate" and estimate.pages == [1]
    assert estimate.data.patient_name == "JUNO TESTWELL"
    assert estimate.data.procedures[0].tooth == "14"
    assert estimate.data.procedures[0].fee == Decimal("125.00")


def test_a_failed_check_and_broken_rules_give_their_reasons():
    _, result = read_one_estimate()
    assert result.documents[0].needs_review == [
        Reason(
            code="fails_npi_check", field="dentist_npi", reason="fails the NPI check", critical=True
        ),
        Reason(code="start_after_end", field="estimate_date", reason="start is after end"),
        Reason(
            code="code_not_listed",
            field="procedures.2.code",
            reason="billing code is not in the table for these dates",
        ),
    ]


def test_the_json_schema_describes_the_added_kinds_format():
    schema = json_schema(DENTAL_ESTIMATE)
    assert schema["properties"]["procedures"]["description"] == (
        "One item per printed line of the treatment table."
    )
    line = schema["properties"]["procedures"]["items"]["properties"]
    assert line["tooth"]["description"] == "The tooth number, as printed."
    # The sentence holds for a reader with no verifier, with one and with several.
    assert schema["properties"]["dentist_npi"]["description"] == (
        "The dentist's NPI. Critical: each verifier reads it again, and the reads are compared."
    )
