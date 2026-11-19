# The pieces a kind is built from: the model base that hides values, field
# specs and the Kind record, which checks itself when built. Also the path
# lists every step reads.
import datetime
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType, UnionType
from typing import Any, Literal, NamedTuple, Protocol, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict

from medstruct.checks import VALUE_CHECKS
from medstruct.codes import CodeTable
from medstruct.result import Reason

# The types a model gives to the field types of a field list. A number keeps what was printed,
# so it is never a float.
Text = str | None
Date = datetime.date | None
Number = int | Decimal | None


class Extracted(BaseModel):
    """Base of every model that holds extracted values.

    Build a kind's model, and every object and list item inside it, on this class, and give
    each field a default: None for a value or an object, `Field(default_factory=list)` for a
    list. Use Text, Date and Number from `medstruct.kinds`, or a Literal of a choice's words
    with `| None`, so that a blank field is None.

    Printing one shows its class and how many fields are filled, never a value. That holds for
    repr and str, for the pretty printers that read __repr_args__, and for the text of a
    validation error. A validation error's `.errors()` still holds the input, so it is never
    passed on.
    """

    # A key the model does not have is refused, so a misspelled key in an answer file is caught.
    model_config = ConfigDict(hide_input_in_errors=True, extra="forbid")

    def _filled(self) -> tuple[int, int]:
        values = [getattr(self, name) for name in type(self).model_fields]
        return sum(1 for v in values if v is not None and v != []), len(values)

    def __repr__(self) -> str:
        filled, total = self._filled()
        return f"{type(self).__name__}({filled} of {total} fields filled)"

    __str__ = __repr__

    def __repr_args__(self) -> list[tuple[str | None, Any]]:
        filled, total = self._filled()
        return [(None, f"{filled} of {total} fields filled")]


# The types a field can have. Each has its own rule for how a value is copied (read.TYPE_RULES)
# and its own conversion into the model's value (wire.py).
FIELD_TYPES = ("text", "name", "id", "code", "date", "number", "phone", "choice", "ssn")


class FieldSpec(NamedTuple):
    """What the model is asked to read into one leaf field of a kind.

    `type` is one of FIELD_TYPES: text, name, id, code, date, number, phone, choice or ssn.
    The model's annotation must agree with it: a date is `Date`, a number is `Number`, a
    choice is a `Literal` of its words or None, and every other type is `Text`. A choice's
    words are written in that Literal and nowhere else, each as a read is matched to it:
    lower case, with an underscore for a space or a hyphen (`partly_approved`). `critical`
    marks a field that must be right, which each verifying read checks. `note` says what the
    field holds and where to find it, in a few plain words; the reading instructions give it
    to the model, and the kind's JSON schema shows it as the field's description. Every
    field needs one.

    `check` names a check on the field's own value, from the table in checks.py: "npi" (the
    NPI check digit, on an id field), "diagnosis_code" (the form of an ICD-10 or ICD-9 code,
    and in the ICD-10-CM or ICD-9-CM list, on a code field) or "birth_date" (not after
    today, on a date field). A value that fails it gets one reason. A phone field is checked
    by its type and names no check. A check on more than one field is a rule of the kind.
    """

    type: str
    critical: bool = False
    note: str = ""
    check: str | None = None


class Rule(Protocol):
    """A check that needs more than one field of a document, such as a start and its end.

    A rule flags what it finds and never changes a value. The built-in rules are
    StartNotAfterEnd, NpiWhenLabelled and CodeInTable, in `medstruct.kinds` beside this class.
    A rule of your own is a small frozen object with:

    - `paths`: every field path the rule reads. A kind refuses, when built, a rule that names
      a path it does not have, so a rule never meets a field that is not there.
    - `single`, if the rule has one: the paths it reads as one value each. A kind refuses,
      when built, a rule with such a path inside a list, where there may be many values.
    - `reasons(kind, data, *, today, code_table)`: `data` is the document's data, an
      instance of the kind's model, with None for a blank field and [] for an empty list.
      `today` is the day of the read, and `code_table` the specialty's table or None. Yield
      one Reason per finding, made with a `medstruct.reasons.Why` and its `about`. Name the
      field with `medstruct.fieldnames.field_path(path, item)`, where item is 0 outside a
      list and counts from 1 inside one, and mark it critical when the field is.

    A rule must handle every document a model can give. An object inside the data, such as
    `data.member`, is None when no field in it holds a value, for every built-in kind; a
    kind that defaults an object to an object of blanks gets that object instead. Handle both,
    and look at the object before any field of it. A value is whatever the page held, so convert nothing without care. A
    rule must not raise: when one does, the library drops the error, which may quote what was
    read, and the read of the whole file fails with a MedstructError that names only the kind
    and the rule's class.

    For example, a rule that a visit does not come before its estimate:

        VISIT_TOO_EARLY = Why("visit_before_estimate", "visit is before the estimate")

        @dataclass(frozen=True)
        class VisitNotBeforeEstimate:
            paths = ("estimate_date", "visit_date")

            def reasons(self, kind, data, *, today, code_table):
                visit, estimate = data.visit_date, data.estimate_date
                if visit is not None and estimate is not None and visit < estimate:
                    critical = kind.fields["visit_date"].critical
                    yield VISIT_TOO_EARLY.about("visit_date", critical=critical)
    """

    @property
    def paths(self) -> tuple[str, ...]: ...

    def reasons(
        self, kind: "Kind", data: BaseModel, *, today: datetime.date, code_table: CodeTable | None
    ) -> Iterator[Reason]:
        """The reasons this rule finds in a document's data. It changes no value."""
        ...


@dataclass(frozen=True)
class Kind:
    """One kind of document: what the sorter is told it is and, for a kind that is read, how.

    `name` is what the sorter answers and what a result's `kind` holds. `description` is
    what the sorter is told the kind is, one sentence or two that start in lower case
    ("a payer's answer to a request for services."). A kind that is sorted but not read is
    `Kind(name, description)`.

    A kind that is read also has:

    - `model`: the pydantic model of a document's data, built on Extracted. Its fields hold
      plain values (Text, Date, Number or a Literal of choices), an object of plain values
      (a model built on Extracted), or a list of such objects. Nothing nests deeper.
    - `fields`: each dotted leaf path of the model ("patient.last_name", "lines.fee"; a
      list's items add no segment of their own) mapped to its FieldSpec. Every leaf has one,
      and nothing else does.
    - `groups`: each field of the model that is a list mapped to a note on what one item of
      it is ("one item per printed row of the fee table.").
    - `reading`: what the reader is told the kind is, so the model can tell the document
      apart from others on the same pages. Full sentences.
    - `rules`: the checks that need more than one field (Rule), each naming paths the kind
      has. A field's own check is named in its FieldSpec.

    A kind checks all of this when it is built and raises ValueError naming the kind and
    the path at fault. `fields` and `groups` are kept as read-only copies.
    """

    name: str
    description: str
    model: type[Extracted] | None = None
    fields: Mapping[str, FieldSpec] = field(default_factory=dict)
    groups: Mapping[str, str] = field(default_factory=dict)
    reading: str = ""
    rules: tuple[Rule, ...] = ()

    def __post_init__(self) -> None:
        # Read-only copies, so no caller can change what every reader asks for.
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))
        object.__setattr__(self, "groups", MappingProxyType(dict(self.groups)))
        problems = _problems(self)
        if problems:
            raise ValueError(f"kind {self.name}: {'; '.join(problems)}")


def _problems(kind: Kind) -> list[str]:
    """Every slip in a kind, each naming the path at fault. Empty when the kind is well made."""
    problems = [] if kind.description.strip() else ["it has no description"]
    if not kind.name or any(c.isspace() for c in kind.name):
        problems.append("its name must be one word, with no spaces")
    if not isinstance(kind.rules, tuple):
        return [*problems, "rules must be a tuple of rules"]
    if kind.model is None:
        if kind.fields or kind.groups or kind.reading or kind.rules:
            problems.append("a kind without a model has no fields, lists, reading or rules")
        return problems
    if not (isinstance(kind.model, type) and issubclass(kind.model, Extracted)):
        return [*problems, "its model must be built on Extracted, which hides values"]
    if not kind.reading.strip():
        problems.append("a kind with a model needs a reading text")
    problems += _shape_problems(kind.model)
    problems += _default_problems(kind.model)
    annotations = dict(_leaves(kind.model))
    leaves = list(annotations)
    problems += [f"{path} has no FieldSpec" for path in leaves if path not in kind.fields]
    problems += [
        f"{path} is not a field of the model" for path in kind.fields if path not in leaves
    ]
    lists = _lists(kind.model)
    problems += [f"the list {name} has no note" for name in lists if name not in kind.groups]
    problems += [f"{name} is not a list of the model" for name in kind.groups if name not in lists]
    problems += [
        f"the list {name} has an empty note"
        for name, note in kind.groups.items()
        if not note.strip()
    ]
    for path, spec in kind.fields.items():
        problems += [f"{path} {slip}" for slip in _spec_problems(spec)]
        if path not in annotations:
            continue
        slip = _annotation_slip(spec, annotations[path])
        if slip:
            problems.append(f"{path} is a {spec.type} field, so its annotation must be {slip}")
        elif spec.type == "choice":
            # A read is matched to a word in its matched form, so a word written any other
            # way would never be found.
            problems += [
                f"{path} has the choice word {word!r}, which no read can give: write "
                f"{choice_form(word)!r}"
                for word in _words(annotations[path]) or ()
                if choice_form(word) != word
            ]
    for rule in kind.rules:
        problems += [
            f"a rule names {path}, which is not a field"
            for path in rule.paths
            if path not in leaves
        ]
        problems += [
            f"the rule {type(rule).__name__} reads {path} as one value, so it cannot be in the "
            f"list {path.split('.')[0]}"
            for path in getattr(rule, "single", ())
            if path.split(".")[0] in lists
        ]
    return problems


def _spec_problems(spec: FieldSpec) -> list[str]:
    problems = []
    if spec.type not in FIELD_TYPES:
        problems.append(f"has a type that is not one of {', '.join(FIELD_TYPES)}")
    if not spec.note.strip():
        problems.append("has no note")
    if spec.check is not None:
        if spec.check not in VALUE_CHECKS:
            problems.append(f"names a check that is not one of {', '.join(VALUE_CHECKS)}")
        elif VALUE_CHECKS[spec.check].field_type != spec.type:
            reads = VALUE_CHECKS[spec.check].field_type
            problems.append(f"names the check {spec.check}, which reads only {reads} fields")
    return problems


# `X | None` and `Optional[X]` are one annotation written two ways.
_OR_NONE = (UnionType, Union)

# The one annotation a date and a number may have, under the name this module gives it. Every
# other type but a choice is Text.
_ANNOTATIONS: dict[str, tuple[str, object]] = {"date": ("Date", Date), "number": ("Number", Number)}


def _annotation_slip(spec: FieldSpec, annotation: object) -> str | None:
    """What a leaf's annotation must be for its spec's type, when it is something else."""
    if spec.type == "choice":
        return None if _words(annotation) is not None else "a Literal of its words | None"
    name, right = _ANNOTATIONS.get(spec.type, ("Text", Text))
    return None if annotation == right else f"{name} (from medstruct.kinds)"


def choice_form(text: str) -> str:
    """A choice as it is matched: lower case, with spaces and hyphens read as underscores."""
    return text.strip().lower().replace(" ", "_").replace("-", "_")


def _words(annotation: object) -> tuple[str, ...] | None:
    """The words of a choice's annotation, a Literal of words `| None`; None for any other."""
    parts = get_args(annotation) if get_origin(annotation) in _OR_NONE else ()
    literals = [part for part in parts if get_origin(part) is Literal]
    if len(parts) != 2 or type(None) not in parts or len(literals) != 1:
        return None
    words = get_args(literals[0])
    return words if all(isinstance(word, str) for word in words) else None


def choice_words(kind: Kind, path: str) -> tuple[str, ...]:
    """The words of a choice field of a kind, in the order of the Literal that holds them,
    the one place they are written. A field of another type has none."""
    holder: object = kind.model
    for name in path.split("."):
        model = _model_in(holder)
        if model is None:
            return ()
        holder = model.model_fields[name].annotation
    return _words(holder) or ()


def _model_in(annotation: object) -> type[BaseModel] | None:
    """The model an annotation holds: itself, optionally, or as the item of a list."""
    if get_origin(annotation) in (*_OR_NONE, list):
        for part in get_args(annotation):
            if found := _model_in(part):
                return found
        return None
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _leaves(model: type[BaseModel], prefix: str = "") -> list[tuple[str, object]]:
    """Leaf paths of a model with their annotations, depth first, in declared order."""
    found: list[tuple[str, object]] = []
    for name, info in model.model_fields.items():
        inner = _model_in(info.annotation)
        if inner:
            found += _leaves(inner, f"{prefix}{name}.")
        else:
            found.append((f"{prefix}{name}", info.annotation))
    return found


def _default_problems(model: type[BaseModel], prefix: str = "") -> list[str]:
    """The fields, at any depth, whose default is not blank, so a blank document could not
    build, or would hold a value the page never gave.

    A plain value defaults to None, and a list is a `list[...]`, never None, that defaults to
    empty. An object may default to None or to an object of blanks.
    """
    problems = []
    for name, info in model.model_fields.items():
        path = f"{prefix}{name}"
        if info.is_required():
            problems.append(f"{path} has no default")
            continue
        inner = _model_in(info.annotation)
        if _holds_list(info.annotation):
            default = info.get_default(call_default_factory=True)
            if get_origin(info.annotation) is not list or default != []:
                problems.append(f"{path} must be a list[...] that defaults to an empty list")
        if inner:
            problems += _default_problems(inner, f"{path}.")
        elif (
            not _holds_list(info.annotation)
            and info.get_default(call_default_factory=True) is not None
        ):
            problems.append(f"{path} must default to None")
    return problems


def _holds_list(annotation: object) -> bool:
    """Whether an annotation is a list, directly or optionally."""
    if get_origin(annotation) in _OR_NONE:
        return any(_holds_list(part) for part in get_args(annotation))
    return get_origin(annotation) is list


def _lists(model: type[BaseModel]) -> list[str]:
    """The fields of a model that are lists."""
    return [name for name, info in model.model_fields.items() if _holds_list(info.annotation)]


def _shape_problems(model: type[BaseModel]) -> list[str]:
    """The fields that nest deeper than the library reads: one object, or one list of objects."""
    problems = []
    for name, info in model.model_fields.items():
        inner = _model_in(info.annotation)
        if inner is not None and not issubclass(inner, Extracted):
            problems.append(f"{name} holds {inner.__name__}, which must be built on Extracted")
            continue
        if _holds_list(info.annotation) and inner is None:
            problems.append(f"{name} is a list of plain values; a list holds objects")
        if inner is None:
            continue
        for part, part_info in inner.model_fields.items():
            if _model_in(part_info.annotation) or _holds_list(part_info.annotation):
                problems.append(f"{name}.{part} nests too deep: an object holds plain values only")
    return problems


def paths_for(kind: Kind, *, read_ssn: bool = True) -> list[str]:
    """Every leaf path of a kind, in the order its model declares them.

    With `read_ssn` false, the Social Security number paths are left out. A kind without a
    model has no paths.
    """
    if kind.model is None:
        return []
    return [p for p, _ in _leaves(kind.model) if read_ssn or kind.fields[p].type != "ssn"]


def critical_paths(kind: Kind) -> list[str]:
    """The paths of a kind that must be right, in the order its model declares them."""
    return [p for p in paths_for(kind) if kind.fields[p].critical]
