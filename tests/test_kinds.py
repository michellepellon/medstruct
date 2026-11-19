# Tests for the eleven built-in kinds, the field lists of the three that have one, and the
# checks a kind makes on itself when built. Values never reach repr.
import datetime
import types
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Optional, Union, get_args, get_origin

import pytest
from pydantic import BaseModel, Field, ValidationError

from medstruct import GENERAL
from medstruct.checks import StartNotAfterEnd, run_checks
from medstruct.kinds import Extracted, FieldSpec, Kind, critical_paths, paths_for
from medstruct.kinds.base import Date, Number, Rule, Text, choice_words
from medstruct.read import first_instructions
from medstruct.reasons import Why
from medstruct.wire import Reading, to_document_data

TODAY = datetime.date(2026, 11, 17)
ENTRY = {"item": 0, "page": 1, "handwritten": False, "sure": True, "status": "read"}

THREE = ["authorization", "referral", "face_sheet"]
kind = GENERAL.kind


def _strip_none(annotation):
    """The annotation without its `| None`."""
    if get_origin(annotation) in (Union, types.UnionType):
        rest = [a for a in get_args(annotation) if a is not type(None)]
        return rest[0] if len(rest) == 1 else annotation
    return annotation


def leaf_annotations(model, prefix=""):
    """Every leaf of a kind's model as (path, annotation), in declared order."""
    found = []
    for name, info in model.model_fields.items():
        inner = _strip_none(info.annotation)
        if get_origin(inner) is list:
            inner = get_args(inner)[0]
        if isinstance(inner, type) and issubclass(inner, BaseModel):
            # A list of models adds no segment of its own: the group name is the prefix.
            found += leaf_annotations(inner, f"{prefix}{name}.")
        else:
            found.append((f"{prefix}{name}", info.annotation))
    return found


def leaf_paths(model, prefix=""):
    """Every leaf of a kind's model, written the way a path is written."""
    return [path for path, _ in leaf_annotations(model, prefix)]


def test_the_eleven_kinds_in_order():
    assert [k.name for k in GENERAL.kinds] == [
        "authorization",
        "referral",
        "face_sheet",
        "clinical_note",
        "diagnostic_evaluation",
        "insurance_card",
        "records_request",
        "payer_notice",
        "cover_sheet",
        "junk",
        "other",
    ]
    assert [k.name for k in GENERAL.kinds if k.model] == THREE


@pytest.mark.parametrize("name", THREE)
def test_field_list_and_model_cannot_drift_apart(name):
    k = kind(name)
    assert set(k.fields) == set(leaf_paths(k.model))


@pytest.mark.parametrize("name", THREE)
def test_the_groups_are_exactly_the_list_fields_of_the_model(name):
    k = kind(name)
    lists = [
        field
        for field, info in k.model.model_fields.items()
        if get_origin(_strip_none(info.annotation)) is list
    ]
    assert sorted(k.groups) == sorted(lists)


@pytest.mark.parametrize("name", THREE)
def test_no_path_has_more_than_two_segments(name):
    # wire._store builds nested data one object deep, so a deeper path would be lost.
    assert all(len(path.split(".")) <= 2 for path in kind(name).fields)


@pytest.mark.parametrize("name", THREE)
def test_field_types_agree_with_the_model(name):
    k = kind(name)
    for path, annotation in leaf_annotations(k.model):
        spec = k.fields[path]
        inner = _strip_none(annotation)
        if spec.type == "date":
            assert inner is datetime.date, path
        elif spec.type == "number":
            assert set(get_args(annotation)) - {type(None)} == {int, Decimal}, path
        elif spec.type == "choice":
            assert get_origin(inner) is Literal, path
            assert choice_words(k, path) == get_args(inner) != (), path
        else:
            assert inner is str, path
            assert choice_words(k, path) == (), path


@pytest.mark.parametrize("name", THREE)
def test_every_field_has_a_note(name):
    k = kind(name)
    assert [path for path, spec in k.fields.items() if not spec.note.strip()] == []


@pytest.mark.parametrize("name", THREE)
def test_every_list_has_a_note_on_what_one_item_is(name):
    k = kind(name)
    assert [group for group, note in k.groups.items() if not note.strip()] == []


def test_a_path_or_a_list_that_kinds_share_has_one_note():
    with_model = [k for k in GENERAL.kinds if k.model is not None]
    for path in {path for k in with_model for path in k.fields}:
        assert len({k.fields[path].note for k in with_model if path in k.fields}) == 1, path
    for group in {group for k in with_model for group in k.groups}:
        assert len({k.groups[group] for k in with_model if group in k.groups}) == 1, group


@pytest.mark.parametrize("name", THREE)
def test_paths_follow_the_models_declared_order(name):
    k = kind(name)
    assert paths_for(k) == leaf_paths(k.model)


def test_critical_fields_of_an_authorization():
    assert set(critical_paths(kind("authorization"))) >= {
        "decision",
        "identifiers.value",
        "member.name",
        "member.id",
        "authorized_period.start",
        "authorized_period.end",
        "total.quantity",
        "services.code",
        "services.approved_quantity",
        "services.frequency",
        "services.reference",
    }
    assert "member.birth_date" not in critical_paths(kind("authorization"))


def test_critical_marks_differ_between_kinds():
    assert "identifiers.value" not in critical_paths(kind("referral"))
    assert "guardians.name" not in critical_paths(kind("referral"))
    assert {"guardians.name", "guardians.phones"} <= set(critical_paths(kind("face_sheet")))
    assert "referring_provider.name" in critical_paths(kind("referral"))


def test_kinds_without_a_model_have_no_paths():
    assert paths_for(kind("junk")) == [] and critical_paths(kind("junk")) == []


def test_turning_ssn_reading_off_removes_its_paths():
    assert "coverages.subscriber_ssn" in paths_for(kind("referral"))
    assert "coverages.subscriber_ssn" not in paths_for(kind("referral"), read_ssn=False)
    assert "coverages.subscriber_ssn" not in paths_for(kind("face_sheet"), read_ssn=False)


def test_an_empty_model_has_nothing_in_it():
    empty = kind("authorization").model()
    assert empty.decision is None and empty.services == [] and empty.member is None


def test_a_field_spec_and_a_kind_have_the_documented_shape():
    assert FieldSpec("text") == FieldSpec("text", False, "", None)
    assert FieldSpec("text", note="the words.").note == "the words."
    assert isinstance(kind("junk"), Kind)


def test_repr_and_str_show_counts_never_values():
    referral = kind("referral").model.model_validate(
        {
            "patient": {"last_name": "Ortiz", "first_name": "Ana"},
            "guardians": [{"name": "Ortiz Senior"}],
            "service_requested": "Ortiz therapy",
        }
    )
    for shown in (repr(referral), str(referral), repr(referral.patient), str(referral.patient)):
        assert "Ortiz" not in shown and "Ana" not in shown
    assert repr(referral.patient).startswith("Patient(")
    assert repr(referral.patient) == "Patient(2 of 11 fields filled)"
    assert repr(referral).startswith("Referral(")
    assert repr(kind("referral").model()).startswith("Referral(")


def test_pretty_printers_show_counts_never_values():
    patient = kind("referral").model.model_validate({"patient": {"last_name": "Ortiz"}}).patient
    args = list(patient.__repr_args__())
    assert args == [(None, "1 of 11 fields filled")]
    assert [repr(v) for v in patient.__rich_repr__()] == ["'1 of 11 fields filled'"]
    assert "Ortiz" not in "".join(str(part) for part in patient.__pretty__(repr))


def test_a_validation_error_from_a_kind_holds_no_input():
    with pytest.raises(ValidationError) as caught:
        kind("authorization").model.model_validate(
            {"decision": "Zebrafish", "member": {"birth_date": "Ortizday"}}
        )
    assert "Zebrafish" not in str(caught.value) and "Ortizday" not in str(caught.value)
    assert "Zebrafish" not in repr(caught.value) and "Ortizday" not in repr(caught.value)


@pytest.mark.parametrize(
    "data",
    [
        {"membr": "Zebrafish"},
        {"member": {"idd": "Zebrafish"}},
        {"services": [{"code": "97153"}, {"cpt": "Zebrafish"}]},
    ],
    ids=["top level", "nested object", "list item"],
)
def test_a_kinds_model_refuses_a_key_it_does_not_have(data):
    with pytest.raises(ValidationError) as caught:
        kind("authorization").model.model_validate(data)
    assert [error["type"] for error in caught.value.errors()] == ["extra_forbidden"]
    assert "Zebrafish" not in str(caught.value) and "Zebrafish" not in repr(caught.value)


def test_a_kinds_fields_cannot_be_changed():
    with pytest.raises(TypeError):
        kind("authorization").fields["decision"] = FieldSpec("text")
    with pytest.raises(TypeError):
        del kind("junk").fields["anything"]
    with pytest.raises(TypeError):
        kind("authorization").groups["services"] = "one item per row."


# What each kind says of itself.


def test_every_kind_says_what_it_is_and_a_kind_with_a_model_says_how_to_read_it():
    for k in GENERAL.kinds:
        assert k.description.strip(), k.name
        assert bool(k.reading.strip()) == (k.model is not None), k.name


def test_a_kind_that_is_sorted_but_not_read_needs_only_a_name_and_a_description():
    memo = Kind("memo", "an invented memo.")
    assert (memo.model, dict(memo.fields), dict(memo.groups), memo.reading, memo.rules) == (
        None,
        {},
        {},
        "",
        (),
    )


def test_the_referral_counts_a_referral_for_any_service():
    assert kind("referral").description.endswith(
        "A referral for any service counts, whatever the provider who receives it offers."
    )


# A kind checks itself when it is built.


class _Line(Extracted):
    tooth: Text = None


class _Estimate(Extracted):
    patient_name: Text = None
    visit_date: Date = None
    lines: list[_Line] = Field(default_factory=list)


GOOD = {
    "patient_name": FieldSpec("name", True, note="the patient's name."),
    "visit_date": FieldSpec("date", note="the date of the visit."),
    "lines.tooth": FieldSpec("text", note="the tooth."),
}


def estimate(fields=GOOD, groups=None, **options):
    groups = {"lines": "one item per line."} if groups is None else groups
    options.setdefault("reading", "An estimate is an invented plan of treatment.")
    return Kind("estimate", "an invented estimate.", _Estimate, fields, groups, **options)


def test_a_well_made_kind_is_built():
    assert paths_for(estimate()) == ["patient_name", "visit_date", "lines.tooth"]


@pytest.mark.parametrize(
    ("fields", "groups", "named"),
    [
        ({k: v for k, v in GOOD.items() if k != "visit_date"}, None, "visit_date"),
        ({**GOOD, "visit_time": FieldSpec("text", note="the time.")}, None, "visit_time"),
        ({**GOOD, "lines.fee": FieldSpec("number", note="the fee.")}, None, "lines.fee"),
        (GOOD, {}, "lines"),
        (GOOD, {"lines": "one item per line.", "notes": "one item per note."}, "notes"),
        (GOOD, {"lines": " "}, "lines"),
        ({**GOOD, "visit_date": FieldSpec("datetime", note="the date.")}, None, "visit_date"),
        ({**GOOD, "visit_date": FieldSpec("date")}, None, "visit_date"),
        ({**GOOD, "visit_date": FieldSpec("date", note="  ")}, None, "visit_date"),
    ],
    ids=[
        "a leaf without a spec",
        "a spec without a leaf",
        "a spec under a list without a leaf",
        "a list without a note",
        "a note without a list",
        "an empty list note",
        "an unknown type",
        "a field without a note",
        "a note of spaces",
    ],
)
def test_a_kind_with_a_slip_names_the_kind_and_the_path(fields, groups, named):
    with pytest.raises(ValueError, match=f"estimate.*{named}"):
        estimate(fields, groups)


def test_a_kind_with_a_model_needs_a_reading_text_and_every_kind_a_description():
    with pytest.raises(ValueError, match="estimate.*reading"):
        estimate(reading="")
    with pytest.raises(ValueError, match="memo.*description"):
        Kind("memo", " ")


def test_a_kind_without_a_model_takes_no_fields_lists_or_reading():
    with pytest.raises(ValueError, match="memo"):
        Kind("memo", "an invented memo.", None, GOOD)
    with pytest.raises(ValueError, match="memo"):
        Kind("memo", "an invented memo.", reading="Read the memo.")


class _Plain(BaseModel):
    name: Text = None


class _Deep(Extracted):
    visit: _Estimate | None = None


class _Values(Extracted):
    teeth: list[str] = Field(default_factory=list)


def test_a_kind_model_must_hide_its_values_and_stay_one_object_deep():
    note = FieldSpec("text", note="a name.")
    with pytest.raises(ValueError, match="plain.*Extracted"):
        Kind("plain", "an invented page.", _Plain, {"name": note}, {}, reading="Read it.")
    with pytest.raises(ValueError, match="deep.*visit.lines"):
        Kind("deep", "an invented page.", _Deep, {}, {}, reading="Read it.")
    with pytest.raises(ValueError, match="values.*teeth"):
        Kind("values", "an invented page.", _Values, {"teeth": note}, {}, reading="Read it.")


# A field's type must agree with its annotation, and a blank document must build.


class _Typed(Extracted):
    written: Text = None
    seen: Date = None
    fee: Number = None
    answer: Literal["yes", "no"] | None = None
    lines: list[_Line] = Field(default_factory=list)


TYPED = {
    "written": FieldSpec("text", note="the words."),
    "seen": FieldSpec("date", note="the date."),
    "fee": FieldSpec("number", note="the fee."),
    "answer": FieldSpec("choice", note="yes or no."),
    "lines.tooth": FieldSpec("text", note="the tooth."),
}


def typed(model=_Typed, name="typed", **changes):
    return Kind(
        name,
        "an invented page.",
        model,
        {**TYPED, **changes},
        {"lines": "one item per line."},
        reading="An invented page.",
    )


def test_a_kind_whose_types_agree_with_its_model_is_built():
    assert paths_for(typed()) == list(TYPED)


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"written": FieldSpec("date", note="the words.")}, "written"),
        ({"written": FieldSpec("number", note="the words.")}, "written"),
        ({"written": FieldSpec("choice", note="yes or no.")}, "written"),
        ({"seen": FieldSpec("choice", note="the date.")}, "seen"),
        ({"seen": FieldSpec("text", note="the date.")}, "seen"),
        ({"fee": FieldSpec("id", note="the fee.")}, "fee"),
        ({"answer": FieldSpec("text", note="yes or no.")}, "answer"),
        ({"lines.tooth": FieldSpec("date", note="the tooth.")}, "lines.tooth"),
    ],
    ids=[
        "date on text",
        "number on text",
        "choice on text",
        "choice on date",
        "text on date",
        "id on number",
        "text on a choice",
        "date on text in a list",
    ],
)
def test_a_type_that_disagrees_with_the_annotation_names_the_kind_and_the_path(changes, named):
    with pytest.raises(ValueError, match=f"typed.*{named}") as caught:
        typed(**changes)
    assert "yes or no" not in str(caught.value) and "the words" not in str(caught.value)


# A choice's words are written once, in the Literal of its annotation.


class _Row(Extracted):
    status: Literal["approved", "partly_approved"] | None = None


class _Sheet(Extracted):
    answer: Literal["yes", "no"] | None = None
    first: _Row | None = None
    rows: list[_Row] = Field(default_factory=list)


def sheet(model=_Sheet):
    choice = FieldSpec("choice", True, note="what the page says.")
    fields = {"answer": choice, "first.status": choice, "rows.status": choice}
    return Kind(
        "sheet", "an invented sheet.", model, fields, {"rows": "one per row."}, reading="A sheet."
    )


def test_a_choice_fields_words_are_those_of_its_literal_wherever_the_field_sits():
    assert choice_words(sheet(), "answer") == ("yes", "no")
    assert choice_words(sheet(), "first.status") == ("approved", "partly_approved")
    assert choice_words(sheet(), "rows.status") == ("approved", "partly_approved")
    # A field of another type has none.
    assert choice_words(typed(), "written") == () == choice_words(typed(), "lines.tooth")


def test_the_instructions_give_a_choices_words_and_a_read_is_matched_to_them():
    of_kind = sheet()
    instructions = first_instructions(of_kind, paths_for(of_kind), None, "an invented clinic")
    assert "answer (choice, critical; one of: yes, no): what the page says." in instructions
    assert (
        "status (choice, critical; one of: approved, partly_approved): what the page says."
        in instructions
    )
    read = {
        "fields": [
            {**ENTRY, "path": "answer", "value": "YES"},
            {**ENTRY, "path": "first.status", "value": "Partly Approved"},
            {**ENTRY, "path": "rows.status", "item": 1, "value": "partly-approved"},
            {**ENTRY, "path": "rows.status", "item": 2, "value": "Declined"},
        ],
        "groups": [{"path": "rows", "count": 2}],
    }
    data, _, reasons = to_document_data(
        of_kind, Reading.model_validate(read), paths=paths_for(of_kind), today=TODAY
    )
    assert (data.answer, data.first.status) == ("yes", "partly_approved")
    assert [row.status for row in data.rows] == ["partly_approved", None]
    assert [(reason.code, reason.field) for reason in reasons] == [
        ("not_converted", "rows.2.status")
    ]


def _with_words(*words):
    class _Network(Extracted):
        network: Literal[words] | None = None

    spec = {"network": FieldSpec("choice", note="in or out of network.")}
    return Kind("claim", "an invented claim.", _Network, spec, {}, reading="A claim.")


@pytest.mark.parametrize(
    ("word", "write"),
    [
        ("In Network", "in_network"),
        ("in network", "in_network"),
        ("in-network", "in_network"),
        ("Yes", "yes"),
        (" yes", "yes"),
    ],
)
def test_a_choice_word_that_no_read_can_give_back_is_refused_when_the_kind_is_built(word, write):
    # A read is matched in lower case with spaces and hyphens as underscores, so a word
    # written any other way would be not_converted every time.
    said = f"claim: network has the choice word {word!r}, which no read can give: write {write!r}"
    with pytest.raises(ValueError, match=said):
        _with_words("out_of_network", word)
    assert choice_words(_with_words("in_network", "out_of_network"), "network") == (
        "in_network",
        "out_of_network",
    )


class _Numbered(Extracted):
    answer: Literal[1, 2] | None = None


class _Required(Extracted):
    answer: Literal["yes", "no"] = "yes"


class _WordsOrText(Extracted):
    answer: Literal["yes", "no"] | str | None = None


@pytest.mark.parametrize("model", [_Numbered, _Required, _WordsOrText])
def test_a_choice_whose_annotation_is_not_a_literal_of_words_or_none_is_refused(model):
    said = "one: .*answer is a choice field, so its annotation must be a Literal of its words"
    with pytest.raises(ValueError, match=said):
        one(model, {"answer": FieldSpec("choice", note="the answer.")})


# Optional[X] is X | None, wherever it is written.


class _WithOptional(Extracted):
    written: Optional[str] = None  # noqa: UP045
    seen: Optional[datetime.date] = None  # noqa: UP045
    fee: Optional[Union[int, Decimal]] = None  # noqa: UP007, UP045
    answer: Optional[Literal["yes", "no"]] = None  # noqa: UP045
    first: Optional[_Line] = None  # noqa: UP045
    lines: list[_Line] = Field(default_factory=list)


class _OptionalItems(Extracted):
    lines: Optional[list[_Line]] = None  # noqa: UP045


class _DeepOptional(Extracted):
    visit: Optional[_Estimate] = None  # noqa: UP045


def test_optional_is_read_as_or_none_wherever_it_is_written():
    built = typed(_WithOptional, **{"first.tooth": FieldSpec("text", note="the tooth.")})
    assert paths_for(built) == ["written", "seen", "fee", "answer", "first.tooth", "lines.tooth"]
    assert choice_words(built, "answer") == ("yes", "no")
    lines = ({"lines.tooth": FieldSpec("text", note="the tooth.")}, {"lines": "one item per line."})
    with pytest.raises(ValueError, match=r"one: lines must be a list\[\.\.\.\] that defaults"):
        one(_OptionalItems, *lines)
    with pytest.raises(ValueError, match="deep: visit.lines nests too deep"):
        Kind("deep", "an invented page.", _DeepOptional, {}, {}, reading="Read it.")


class _NoNone(Extracted):
    written: str = ""


class _NoDefault(Extracted):
    written: Text


class _ListNoDefault(Extracted):
    lines: list[_Line]


class _PlainLine(BaseModel):
    tooth: Text = None


class _PlainItems(Extracted):
    lines: list[_PlainLine] = Field(default_factory=list)


class _PlainObject(Extracted):
    visit: _PlainLine | None = None


def one(model, fields, groups=None):
    return Kind("one", "an invented page.", model, fields, groups or {}, reading="Read it.")


def test_a_field_that_cannot_be_blank_is_refused():
    with pytest.raises(ValueError, match="one.*written"):
        one(_NoNone, {"written": FieldSpec("text", note="the words.")})
    with pytest.raises(ValueError, match="one.*written.*default"):
        one(_NoDefault, {"written": FieldSpec("text", note="the words.")})
    with pytest.raises(ValueError, match="one.*lines.*default"):
        one(
            _ListNoDefault,
            {"lines.tooth": FieldSpec("text", note="the tooth.")},
            {"lines": "one item per line."},
        )


class _FilledLeaf(Extracted):
    written: Text = "invented words"


class _FilledChoice(Extracted):
    answer: Literal["yes", "no"] | None = "yes"


class _FilledItem(Extracted):
    lines: list[_FilledLeaf] = Field(default_factory=list)


class _OptionalList(Extracted):
    lines: list[_Line] | None = None


class _FilledList(Extracted):
    lines: list[_Line] = Field(default_factory=lambda: [_Line()])


def test_a_field_whose_default_is_not_blank_is_refused():
    # A blank read would leave the default in the data, as if the page said it.
    with pytest.raises(ValueError, match="one: written must default to None"):
        one(_FilledLeaf, {"written": FieldSpec("text", note="the words.")})
    with pytest.raises(ValueError, match="one: lines.written must default to None"):
        one(
            _FilledItem,
            {"lines.written": FieldSpec("text", note="the words.")},
            {"lines": "one item per line."},
        )
    with pytest.raises(ValueError, match="one: answer must default to None"):
        one(
            _FilledChoice,
            {"answer": FieldSpec("choice", note="the answer.")},
        )


def test_a_list_that_may_be_none_or_starts_full_is_refused():
    lines = ({"lines.tooth": FieldSpec("text", note="the tooth.")}, {"lines": "one item per line."})
    with pytest.raises(ValueError, match=r"one: lines must be a list\[\.\.\.\] that defaults"):
        one(_OptionalList, *lines)
    with pytest.raises(ValueError, match=r"one: lines must be a list\[\.\.\.\] that defaults"):
        one(_FilledList, *lines)


def test_an_object_or_list_item_not_built_on_extracted_is_named_as_such():
    with pytest.raises(ValueError, match="one.*lines.*Extracted"):
        one(_PlainItems, {}, {"lines": "one item per line."})
    with pytest.raises(ValueError, match="one.*visit.*Extracted"):
        one(_PlainObject, {"visit": FieldSpec("text", note="the visit.")})


@pytest.mark.parametrize("name", ["", "dental estimate", " memo", "memo\n"])
def test_a_kind_name_that_is_empty_or_has_spaces_is_refused(name):
    with pytest.raises(ValueError, match="name"):
        Kind(name, "an invented memo.")


def test_a_path_with_spaces_is_refused():
    with pytest.raises(ValueError, match="typed.*lines. tooth"):
        typed(**{"lines. tooth": FieldSpec("text", note="the tooth.")})


def test_rules_that_are_not_in_a_tuple_are_refused():
    rule = StartNotAfterEnd("visit_date", "visit_date")
    for rules in (rule, [rule]):
        with pytest.raises(ValueError, match="estimate: rules must be a tuple of rules"):
            estimate(rules=rules)


# A rule of an adopter's own, written as the Rule docstring shows.

VISIT_TOO_EARLY = Why("visit_before_estimate", "visit is before the estimate")


@dataclass(frozen=True)
class VisitNotBeforeEstimate:
    paths = ("estimate_date", "visit_date")

    def reasons(self, kind, data, *, today, code_table):
        visit, estimate = data.visit_date, data.estimate_date
        if visit is not None and estimate is not None and visit < estimate:
            critical = kind.fields["visit_date"].critical
            yield VISIT_TOO_EARLY.about("visit_date", critical=critical)


class _Visit(Extracted):
    estimate_date: Date = None
    visit_date: Date = None


def test_a_rule_written_as_the_docstring_shows_is_run_with_the_kind():
    visit = Kind(
        "visit",
        "an invented visit.",
        _Visit,
        {
            "estimate_date": FieldSpec("date", note="the date of the estimate."),
            "visit_date": FieldSpec("date", True, note="the date of the visit."),
        },
        reading="An invented visit.",
        rules=(VisitNotBeforeEstimate(),),
    )
    early = _Visit(estimate_date=datetime.date(2026, 3, 2), visit_date=datetime.date(2026, 3, 1))
    reasons = run_checks(visit, early, today=datetime.date(2026, 11, 16), code_table=None)
    assert [(r.code, r.field, r.critical) for r in reasons] == [
        ("visit_before_estimate", "visit_date", True)
    ]
    assert "class VisitNotBeforeEstimate:" in Rule.__doc__
