# Scores readings against hand-checked answer files and counts, field by field, what
# was right, wrong, missed or made up. A report prints counts and tokens, never a value.
import json
import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal, NamedTuple, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from medstruct.errors import MedstructError, ModelError
from medstruct.fieldnames import field_path, spec_path
from medstruct.kinds import Kind, paths_for
from medstruct.reader import Reader
from medstruct.reasons import ITEM_COUNTS_DIFFER, READS_DISAGREE
from medstruct.result import Disposition, Document, FieldConfidence, FileResult, Step, Usage
from medstruct.specialty import Specialty
from medstruct.stats import upper_bound
from medstruct.wire import tidy


class AnswerDocument(BaseModel):
    """One document of a file as a person checked it, as an answer file writes it.

    `data` is in the format of the document's kind. It is None for a kind that is not read,
    or when nobody has checked the fields yet; then no field of the document is scored.
    `unsure` names the fields the person could not settle: a field's dotted path, with a list
    item's number after the list's name (services.2.code), or a list's name alone for every
    field of every item. Such a field is not scored, whatever the reader gave for it.

    Nothing here is checked against a kind: `check_answers` does that, and gives the answers
    a score is made from.
    """

    # A key the format does not have is refused, as it is in the answer file around it.
    model_config = ConfigDict(hide_input_in_errors=True, extra="forbid")

    kind: str
    pages: list[int]
    # Answers for real files are patient data, and a failing assert prints a repr.
    data: dict[str, Any] | None = Field(repr=False)
    unsure: list[str] = Field(default=[], repr=False)


class _AnswerFile(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, extra="forbid")

    documents: list[AnswerDocument]


@dataclass(frozen=True)
class Answer:
    """One answer document checked against its kind, once: `kind` is the kind itself, and
    `data` the answer's data built into the kind's model, or None where the answer has none.
    Only `check_answers` and `load_answers` make one. Printing it shows no data."""

    kind: Kind = field(repr=False)
    pages: list[int]
    data: BaseModel | None = field(repr=False)
    unsure: list[str] = field(repr=False)

    def __repr__(self) -> str:
        return f"Answer(kind={self.kind.name!r}, pages={self.pages!r})"


class Counts(BaseModel):
    """What happened to one field across the documents scored. Two counts add up with `+`.

    `right` and `wrong` count values both the read and the answer have. `missed` counts a
    value only the answer has, `made_up` one only the read has. Of the wrong, made-up and
    missed, `flagged` counts those a reason points at, and `silent_errors` those of a
    critical field that no reason points at.
    """

    right: int = 0
    wrong: int = 0
    missed: int = 0
    made_up: int = 0
    flagged: int = 0
    silent_errors: int = 0

    def __add__(self, other: "Counts") -> "Counts":
        return Counts(
            **{name: getattr(self, name) + getattr(other, name) for name in Counts.model_fields}
        )


CONFIDENCE = 0.95
UNFLAGGED_FIELDS = (
    "critical fields no reason points at: none on the field, its list, its whole document or "
    "its file; one is wrong when its value is wrong, made up or missed"
)
UNFLAGGED_DOCUMENTS = (
    "documents nobody is asked to look at: a document found with no reason on it or on its "
    "file, and a document of the answers that was never found, in a file with no reason; one "
    "is wrong when the answers hold no document of its kind where it sits, when it was never "
    "found, or when a critical field of it is wrong, made up or missed"
)
BOUNDS_CAVEAT = (
    "the bound on fields treats each field as its own trial; fields of one document tend to "
    "be right or wrong together, so the true rate may lie above it. the bound on documents "
    "does not rest on that, but it holds only for documents like the ones scored: files of "
    "one sender or one template are alike, so they count for less than their number and say "
    "nothing of a sender or a template that was not scored."
)
ROWS_STAND_ALONE = "each row's bound holds with 95% confidence on its own, not for all rows at once"
Outcome = Literal["right", "wrong", "missed", "made_up", "not_scored"]
_DISPOSITIONS: tuple[Disposition, ...] = get_args(Disposition)


class FieldOutcome(BaseModel):
    """One field of one document, compared with its answer or left out because the answers
    mark it unsure. It holds places, names and codes, never a value or a file name.

    `file` is the file's place in the folder's sorted listing and `document` the answer's
    place in its answer file, both from 1, so the same field lines up across two runs over
    one folder. `document` is None for a read document the answers do not hold: one paired
    with no answer, or with an answer of another kind. Every value in it is made up.
    `field` is the field's name in the document (services.2.code). `outcome` is right,
    wrong, missed or made_up as in Counts, or not_scored. `confidence` is the reader's for
    the field, or None when the reader noted nothing for it. `reasons` holds the code of each
    reason that names the field or its list, once each, and `document_reasons` the code of
    each reason that names no field, on the document or on its file. `pages` are the read
    document's pages, or the answer's when no read document matched it; then each value of
    the answer is missed.
    """

    file: int
    document: int | None
    kind: str
    field: str
    critical: bool
    outcome: Outcome
    confidence: FieldConfidence | None
    reasons: list[str]
    pages: list[int]
    document_reasons: list[str] = []

    @property
    def flagged(self) -> bool:
        """Whether a reason points at this field: one names it or its list, or its document
        or its file has one that names no field. A person who works through every reason is
        led to it. A field in doubt always has such a reason, so its confidence adds nothing
        here."""
        return bool(self.reasons or self.document_reasons)

    @property
    def unflagged(self) -> bool:
        """Whether this is a critical field that was scored and that no reason points at,
        whether the reader gave it a value or left it out: nobody is asked to look at it."""
        return self.critical and self.outcome != "not_scored" and not self.flagged

    @property
    def wrong(self) -> bool:
        """Whether the field was scored and the read did not give the answer's value."""
        return self.outcome in ("wrong", "missed", "made_up")


class DocumentOutcome(BaseModel):
    """One document the scoring could judge: a document the reader found, or a document of
    the answers that it never found. It holds places and a kind, never a value.

    `document` is the answer's place in its answer file, from 1, or None for a document found
    that the answers do not hold where it sits. `unflagged` is True when nobody is asked to
    look: there is no reason on the document, if it was found, and none on its file. `wrong`
    is True for a document found that the answers do not hold, for a document of the answers
    never found, and for a document with a critical field that is wrong, made up or missed.
    A document found, of a kind that is read, whose answer nobody checked cannot be judged,
    and has no outcome.
    """

    file: int
    document: int | None
    kind: str
    pages: list[int]
    unflagged: bool
    wrong: bool


class Tally(NamedTuple):
    """How many were counted, fields or documents, and how many of them were wrong."""

    total: int
    wrong: int

    @property
    def bound(self) -> float | None:
        """The share of them that may be wrong, at most, with 95% confidence; None when
        nothing was counted, as there is then nothing to bound."""
        return upper_bound(self.wrong, self.total, CONFIDENCE) if self.total else None


def _tally(lines: Iterable[FieldOutcome]) -> Tally:
    counted = [line.wrong for line in lines]
    return Tally(total=len(counted), wrong=sum(counted))


class ScoreReport(BaseModel):
    """Counts from scoring one file or many. Two reports add up with `+`.

    `fields` holds one FieldOutcome per field compared or left out, and every count of fields
    is worked out from those lines, so no two of them can disagree: each field's Counts, the
    fields left out, what the verifying reads caught, the right values flagged, the unflagged
    critical fields with their silent errors, and the breakdowns by confidence and by reason.
    `documents` holds one DocumentOutcome per document that could be judged, from which the
    unflagged documents are counted, and `failed_files` the place of each file that failed.

    The counts of files and documents are kept as numbers. `documents_read` counts the
    documents the reader found, `documents_in_answers` those the answer files hold, and
    `documents_flagged` the documents found that need a person: one with a reason of its own,
    or in a file with a reason. `by_action` holds the requests and tokens of each action
    (sort, read, verify) by model. `dispositions` counts the files scored by the reader's
    disposition, and `spam_holding_a_read_kind` the files it called spam whose answers hold
    a document of a kind that is read: the costly error, where a caller who throws spam away
    unseen loses a document. A report holds no value from a page and no file name, so it can
    be shared.
    """

    files: int = 0
    no_answers: int = 0
    drafts_waiting: int = 0
    files_failed: int = 0
    documents_read: int = 0
    documents_in_answers: int = 0
    documents_flagged: int = 0
    documents_matched: int = 0
    documents_extra: int = 0
    documents_missed: int = 0
    wrong_kind: int = 0
    usage: Usage = Usage()
    by_action: dict[str, dict[str, Usage]] = {}
    dispositions: dict[Disposition, int] = Field(default={}, exclude=True)
    spam_holding_a_read_kind: int = Field(default=0, exclude=True)
    fields: list[FieldOutcome] = Field(default=[], exclude=True)
    failed_files: list[int] = Field(default=[], exclude=True)
    documents: list[DocumentOutcome] = Field(default=[], exclude=True)

    def __add__(self, other: "ScoreReport") -> "ScoreReport":
        by_action = {action: dict(models) for action, models in self.by_action.items()}
        for action, models in other.by_action.items():
            mine = by_action.setdefault(action, {})
            for model, usage in models.items():
                mine[model] = mine.get(model, Usage()) + usage
        dispositions = dict(self.dispositions)
        for disposition, files in other.dispositions.items():
            dispositions[disposition] = dispositions.get(disposition, 0) + files
        sums = {
            name: getattr(self, name) + getattr(other, name)
            for name in ScoreReport.model_fields
            if name not in ("by_action", "dispositions")
        }
        return ScoreReport(**sums, by_action=by_action, dispositions=dispositions)

    def _scored(self) -> list[FieldOutcome]:
        return [line for line in self.fields if line.outcome != "not_scored"]

    def by_field(self) -> dict[str, Counts]:
        """Each field's Counts across the documents scored, under `kind:path`."""
        table: dict[str, Counts] = {}
        for line in self._scored():
            counts = Counts(**{line.outcome: 1})
            counts.flagged = int(line.wrong and line.flagged)
            counts.silent_errors = int(line.wrong and line.unflagged)
            key = f"{line.kind}:{spec_path(line.field)}"
            table[key] = table.get(key, Counts()) + counts
        return table

    def not_scored(self) -> int:
        """The fields left out of every count because the answers mark them unsure."""
        return len(self.fields) - len(self._scored())

    def caught_by_verifiers(self) -> int:
        """The wrong and made-up values in a field or list where a verifying read disagreed
        with the first."""
        return sum(
            1
            for line in self._scored()
            if line.outcome in ("wrong", "made_up") and _VERIFYING_CODES & set(line.reasons)
        )

    def flagged_right(self) -> int:
        """The right values the reader asked a person to look at: what the safeguards cost."""
        return sum(1 for line in self._scored() if line.outcome == "right" and line.flagged)

    def silent_errors(self) -> dict[str, int]:
        """The unflagged critical fields that are wrong, by what went wrong: a wrong value,
        a made-up value, or a value the reader left out. Nobody is asked to look at any."""
        errors = [line.outcome for line in self._scored() if line.unflagged and line.wrong]
        return {outcome: errors.count(outcome) for outcome in ("wrong", "made_up", "missed")}

    def unflagged_critical(self) -> Tally:
        """The critical fields no reason points at (FieldOutcome.unflagged), and how many of
        them are wrong: the silent errors, this one number wherever it is given."""
        unflagged = sum(1 for line in self._scored() if line.unflagged)
        return Tally(total=unflagged, wrong=sum(self.silent_errors().values()))

    def unflagged_documents(self) -> Tally:
        """The documents nobody is asked to look at (DocumentOutcome.unflagged), and how many
        of them are wrong."""
        unflagged = [document.wrong for document in self.documents if document.unflagged]
        return Tally(total=len(unflagged), wrong=sum(unflagged))

    def critical_flagged(self) -> int:
        """The critical fields scored that a reason points at: what a person is sent to."""
        return sum(1 for line in self._scored() if line.critical and line.flagged)

    def by_confidence(self) -> dict[str, Tally]:
        """The values the reader gave, and how many were wrong, for each confidence a value
        can have. A field it gave no value for is counted by `not_given`."""
        given = [line for line in self._scored() if line.outcome != "missed"]
        return {
            confidence: _tally(line for line in given if line.confidence == confidence)
            for confidence in ("confirmed", "single", "doubtful")
        }

    def not_given(self) -> tuple[int, int]:
        """The values the answers hold that the reader gave none for, and how many of those
        a reason points at. Every one of them is wrong, so no bound is given."""
        flagged = [line.flagged for line in self._scored() if line.outcome == "missed"]
        return len(flagged), sum(flagged)

    def by_reason(self) -> dict[str, Tally]:
        """For each reason code given, the scored fields it named and how many were wrong."""
        codes = sorted({code for line in self._scored() for code in line.reasons})
        return {
            code: _tally(line for line in self._scored() if code in line.reasons) for code in codes
        }

    def by_disposition(self) -> dict[Disposition, int]:
        """The files scored for each disposition, every one of the four, in their order."""
        return {disposition: self.dispositions.get(disposition, 0) for disposition in _DISPOSITIONS}

    def as_dict(self) -> dict[str, Any]:
        """The whole report as JSON-ready data: every count, and each breakdown with its bound.
        A bound is null where nothing was counted."""
        fields, documents = self.unflagged_critical(), self.unflagged_documents()
        silent, (not_given, not_given_flagged) = self.silent_errors(), self.not_given()
        return {
            **self.model_dump(mode="json"),
            "dispositions": {
                "files": self.by_disposition(),
                "spam_holding_a_read_kind": self.spam_holding_a_read_kind,
            },
            "by_field": {name: counts.model_dump() for name, counts in self.by_field().items()},
            "not_scored": self.not_scored(),
            "caught_by_verifiers": self.caught_by_verifiers(),
            "flagged_right": self.flagged_right(),
            "usage_complete": not self.files_failed,
            "confidence_level": CONFIDENCE,
            "silent_errors": fields.wrong,
            "unflagged_critical": {
                "fields": fields.total,
                "wrong": fields.wrong,
                "wrong_values": silent["wrong"],
                "made_up": silent["made_up"],
                "missed": silent["missed"],
                "upper_bound": fields.bound,
            },
            "unflagged_critical_note": UNFLAGGED_FIELDS,
            "unflagged_documents": {
                "documents": documents.total,
                "wrong": documents.wrong,
                "upper_bound": documents.bound,
            },
            "unflagged_documents_note": UNFLAGGED_DOCUMENTS,
            "bounds_note": BOUNDS_CAVEAT,
            "critical_flagged": self.critical_flagged(),
            "by_confidence": {
                name: {"fields": tally.total, "wrong": tally.wrong, "upper_bound": tally.bound}
                for name, tally in self.by_confidence().items()
            },
            "by_confidence_note": ROWS_STAND_ALONE,
            "values_not_given": {"fields": not_given, "flagged": not_given_flagged},
            "by_reason": {
                code: {"fields": tally.total, "wrong": tally.wrong}
                for code, tally in self.by_reason().items()
            },
        }

    def floor(self) -> str:
        """Words saying why the usage is a floor when a file failed, or nothing when none did.
        A failed file's requests are counted as far as its read reported them, and a request
        that failed reports no tokens."""
        if not self.files_failed:
            return ""
        return (
            f"; {_count(self.files_failed, 'failed file')} counted as far as known: a request "
            "that failed reports no tokens"
        )

    def detail(self) -> str:
        """One JSON line per field compared or left out, each ending in a newline."""
        return "".join(line.model_dump_json() + "\n" for line in self.fields)

    def as_text(self) -> str:
        """The counts as lines of text: files and documents, each field, the totals and
        breakdowns, then requests and tokens."""
        share = (
            f" ({round(100 * self.documents_flagged / self.documents_read)}%)"
            if self.documents_read
            else ""
        )
        lines = [
            (
                f"files: {self.files} scored, {self.files_failed} failed, "
                f"no answers: {self.no_answers}, drafts waiting: {self.drafts_waiting}"
            ),
            (
                f"documents: {self.documents_read} found, {self.documents_in_answers} in the "
                f"answers, {self.documents_matched} matched, {self.wrong_kind} wrong kind, "
                f"{self.documents_extra} extra, {self.documents_missed} missed"
            ),
            f"need a person: {self.documents_flagged} of {self.documents_read} documents{share}",
            (
                "files by disposition: "
                + ", ".join(f"{files} {name}" for name, files in self.by_disposition().items())
                + f"; {self.spam_holding_a_read_kind} called spam whose answers hold a document "
                "of a kind that is read"
            ),
            "",
        ]
        by_field = self.by_field()
        total = sum(by_field.values(), Counts())
        rows = [[name, *by_field[name].model_dump().values()] for name in sorted(by_field)]
        rows.append(["total", *total.model_dump().values()])
        lines += text_table(["field", *Counts.model_fields], rows)
        fields, documents = self.unflagged_critical(), self.unflagged_documents()
        silent, (not_given, not_given_flagged) = self.silent_errors(), self.not_given()
        lines += [
            "",
            f"silent errors: {fields.wrong}",
            (
                f"unflagged critical fields: {fields.total}, {fields.wrong} wrong: "
                f"{_count(silent['wrong'], 'wrong value')}, {silent['made_up']} made up, "
                f"{silent['missed']} missed"
            ),
            _at_most(fields, "unflagged critical fields"),
            UNFLAGGED_FIELDS,
            f"unflagged documents: {documents.total}, {documents.wrong} wrong",
            _at_most(documents, "unflagged documents"),
            UNFLAGGED_DOCUMENTS,
            BOUNDS_CAVEAT,
            f"critical fields a reason points at: {self.critical_flagged()}",
            f"caught by a verifying read: {self.caught_by_verifiers()}",
            f"right but flagged: {self.flagged_right()}",
            f"left out of the count: {_count(self.not_scored(), 'field')} the answers mark unsure",
            "",
        ]
        lines += text_table(
            ["confidence", "fields", "wrong", "at_most_wrong"],
            [
                [name, tally.total, tally.wrong, _percent(tally.bound)]
                for name, tally in self.by_confidence().items()
            ],
        )
        lines += [
            ROWS_STAND_ALONE,
            (
                f"values the answers hold that the reader gave none for: {not_given}, "
                f"{not_given_flagged} of them with a reason pointing at it"
            ),
        ]
        reasons = self.by_reason()
        if reasons:
            lines.append("")
            lines += text_table(
                ["reason", "fields", "wrong"],
                [[code, tally.total, tally.wrong] for code, tally in reasons.items()],
            )
        if self.by_action:
            lines.append("")
            lines += text_table(
                ["action", "model", "requests", "input_tokens", "output_tokens"],
                [
                    [action, model, *usage.model_dump().values()]
                    for action, models in self.by_action.items()
                    for model, usage in sorted(models.items())
                ],
                left=2,
            )
        lines += [
            "",
            (
                f"usage: {'at least ' if self.files_failed else ''}{self.usage.requests} "
                f"requests, {self.usage.input_tokens} input tokens, "
                f"{self.usage.output_tokens} output tokens{self.floor()}"
            ),
        ]
        return "\n".join(lines)


def _count(number: int, noun: str) -> str:
    """A number and its noun, which takes an s unless the number is 1."""
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _percent(share: float | None) -> str:
    """A share as a percentage, or nothing where there is no bound to give."""
    return "" if share is None else f"{100 * share:.2f}%"


def _at_most(tally: Tally, what: str) -> str:
    """The line that gives a tally's bound, or says there is none."""
    if tally.bound is None:
        return f"no bound on {what}: none was counted"
    return f"at most {_percent(tally.bound)} of {what} are wrong, with {CONFIDENCE:.0%} confidence"


def text_table(
    headings: Sequence[str], rows: Sequence[Sequence[object]], left: int = 1
) -> list[str]:
    """Lines of a table: the first `left` columns aligned left, the rest right, two spaces
    apart."""
    cells = [[str(cell) for cell in row] for row in [headings, *rows]]
    widths = [max(len(row[column]) for row in cells) for column in range(len(headings))]
    return [
        "  ".join(
            cell.ljust(width) if column < left else cell.rjust(width)
            for column, (cell, width) in enumerate(zip(row, widths, strict=True))
        ).rstrip()
        for row in cells
    ]


_FILE_NAMES = frozenset({"documents", "kind", "pages", "data", "unsure"})


def load_answers(path: Path, *, specialty: Specialty) -> list[Answer]:
    """Return the documents of an answer file, checked against the specialty's kinds.

    An answer file is JSON: {"documents": [{"kind": ..., "pages": [...], "data": ...,
    "unsure": [...]}]}, `unsure` optional. Each kind is one of the specialty's, and each name
    in `unsure` is a field of the document's kind.

    Raises:
        MedstructError: the file cannot be read or does not fit. What is inside an answer
            file is patient data, so the message names only the path and where in the file
            the trouble is, by known field names and by places counted from 1. No error
            from reading or parsing the file is kept, not even as the cause.
    """
    answers, problem = _read_answers(Path(path), specialty)
    if problem is not None:
        raise MedstructError(f"{path} {problem}")
    return answers


def check_answers(documents: Sequence[AnswerDocument], *, specialty: Specialty) -> list[Answer]:
    """Check answer documents against the specialty's kinds, as `load_answers` checks a file's.

    Each document's kind is found and its data built into the kind's model here, once.

    Raises:
        MedstructError: a document names no kind of the specialty, has data that does not fit
            its kind's format, or names in `unsure` no field of its kind. The message says
            where, by known field names and by places counted from 1, never a key or a value.
    """
    answers, problem = _checked(documents, specialty)
    if problem is not None:
        raise MedstructError(f"an answer {problem}")
    return answers


def _read_answers(path: Path, specialty: Specialty) -> tuple[list[Answer], str | None]:
    """The documents of an answer file, or what is wrong with it."""
    try:
        raw = path.read_bytes()
    except OSError:
        return [], "cannot be read"
    try:
        content = json.loads(raw)
    except json.JSONDecodeError as error:
        return [], f"is not valid JSON (line {error.lineno}, column {error.colno})"
    except ValueError:  # bytes that are not text
        return [], "is not JSON text"
    try:
        documents = _AnswerFile.model_validate(content).documents
    except ValidationError as error:
        return [], _trouble(error, _FILE_NAMES, "")
    return _checked(documents, specialty)


def _checked(
    documents: Sequence[AnswerDocument], specialty: Specialty
) -> tuple[list[Answer], str | None]:
    """The documents as answers of the specialty's kinds, or what is wrong with the first that
    does not fit, and where. Places count from 1, as an item's number in a field's name does."""
    kinds = {of_kind.name: of_kind for of_kind in specialty.kinds}
    answers = []
    for number, document in enumerate(documents, start=1):
        where = f"documents.{number}"
        of_kind = kinds.get(document.kind)
        if of_kind is None:
            return [], f"names no kind of document at {where}.kind"
        data, problem = _checked_data(of_kind, document.data, f"{where}.data")
        if problem is not None:
            return [], problem
        # The name itself is never printed: a person may have typed a value there.
        for place, name in enumerate(document.unsure, start=1):
            if not _names_a_field(of_kind, document.data, name):
                return [], f"names in unsure no field of its kind at {where}.unsure.{place}"
        answers.append(Answer(of_kind, document.pages, data, document.unsure))
    return answers, None


_ITEM_NUMBER = re.compile(r"[1-9][0-9]*")


def _names_a_field(of_kind: Kind, data: dict[str, Any] | None, name: str) -> bool:
    """Whether a name is a field of the answer: a path outside any list, a list's name alone,
    or a list's name, the number of an item the answer's list holds (ASCII digits from 1, no
    leading zero), and the path of a field inside the item."""
    group, *rest = name.split(".")
    if group not in of_kind.groups:
        return name in of_kind.fields
    if not rest:
        return True
    item, *inside = rest
    items = (data or {}).get(group) or []
    return (
        _ITEM_NUMBER.fullmatch(item) is not None
        and int(item) <= len(items)
        and bool(inside)
        and ".".join([group, *inside]) in of_kind.fields
    )


def _checked_data(
    of_kind: Kind, data: dict[str, Any] | None, where: str
) -> tuple[BaseModel | None, str | None]:
    """An answer's data built into its kind's model, or what is wrong with it."""
    # The validation error never leaves this function, so a caller raises without chaining it.
    if of_kind.model is None:
        return None, (
            None if data is None else f"has data for a kind that has no format at {where}"
        )
    if data is None:
        return None, None
    try:
        return of_kind.model.model_validate(data), None
    except ValidationError as error:
        names = {name for path in of_kind.fields for name in path.split(".")}
        return None, _trouble(error, names, where)


def _trouble(error: ValidationError, known: set[str] | frozenset[str], where: str) -> str:
    """Where the first error of a validation is, from known names and places only. A place
    in a list counts from 1."""
    # A key the format does not have is never printed: a person may have typed a value there.
    # For such a key the location is the object that holds it.
    first = error.errors()[0]
    loc = first["loc"]
    unknown_key = first["type"] == "extra_forbidden"
    if unknown_key:
        loc = loc[:-1]
    parts = [where] if where else []
    for part in loc:
        if isinstance(part, int):
            parts.append(str(part + 1))
        elif part in known:
            parts.append(part)
        else:
            break
    location = ".".join(parts) or "the top"
    if unknown_key:
        return f"has a key that is not in the format in {location}"
    return f"has something that does not fit the format at {location}"


def _pairs(documents: Sequence[Document], answers: Sequence[Answer]) -> list[tuple[int, int]]:
    """Read documents paired with answers by the pages they share, the largest share first."""
    # Among equal shares, a pair of the same kind comes first.
    shares = sorted(
        (
            -len(set(document.pages) & set(answer.pages)),
            document.kind != answer.kind.name,
            d,
            a,
        )
        for d, document in enumerate(documents)
        for a, answer in enumerate(answers)
    )
    used_documents, used_answers, pairs = set(), set(), []
    for negative_share, _, d, a in shares:
        if negative_share < 0 and d not in used_documents and a not in used_answers:
            used_documents.add(d)
            used_answers.add(a)
            pairs.append((d, a))
    return pairs


def _text(value: object) -> str | None:
    """A stored value as text, or None when there is no value."""
    if value is None:
        return None
    text = value.isoformat() if isinstance(value, date) else str(value)
    return text if text.strip() else None


def _lookup(data: object, dotted: str) -> object:
    for part in dotted.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def _values(of_kind: Kind, data: BaseModel | dict[str, Any] | None) -> dict[tuple[str, int], str]:
    """The text of every filled field of a document's data, by path and item number. A
    result read back from JSON holds its data as a dict."""
    if data is None:
        return {}
    dumped = data.model_dump() if isinstance(data, BaseModel) else data
    values = {}
    for path in paths_for(of_kind):
        group, _, rest = path.partition(".")
        if group in of_kind.groups:
            held = [(item, _lookup(entry, rest)) for item, entry in enumerate(dumped[group], 1)]
        else:
            held = [(0, _lookup(dumped, path))]
        for item, value in held:
            if (text := _text(value)) is not None:
                values[(path, item)] = text
    return values


def _codes(of_kind: Kind, document: Document, name: str) -> list[str]:
    """The codes of the reasons that name this field or its list, in order, once each."""
    group = name.split(".")[0]
    named = (name, group) if group in of_kind.groups else (name,)
    codes = [reason.code for reason in document.needs_review if reason.field in named]
    return list(dict.fromkeys(codes))


_VERIFYING_CODES = frozenset({READS_DISAGREE.code, ITEM_COUNTS_DIFFER.code})


def _lines(
    of_kind: Kind,
    read: Document,
    expected_data: BaseModel | None,
    unsure: Sequence[str],
    *,
    file: int,
    document: int | None,
    file_reasons: Sequence[str],
) -> list[FieldOutcome]:
    """One line for each field that a read document or its answer fills: its outcome, or that
    it is not scored because the answer marks it unsure."""
    read_values = _values(of_kind, read.data)
    answer_values = _values(of_kind, expected_data)
    whole = [reason.code for reason in read.needs_review if reason.field is None]
    document_reasons = list(dict.fromkeys([*whole, *file_reasons]))
    lines = []
    for path, item in sorted(read_values.keys() | answer_values.keys()):
        name = field_path(path, item)
        spec = of_kind.fields[path]
        got, expected = read_values.get((path, item)), answer_values.get((path, item))
        outcome: Outcome
        if name in unsure or (item and path.split(".")[0] in unsure):
            outcome = "not_scored"
        elif got is None:
            outcome = "missed"
        elif expected is None:
            outcome = "made_up"
        elif tidy(got, spec.type) == tidy(expected, spec.type):
            outcome = "right"
        else:
            outcome = "wrong"
        info = read.fields.get(name)
        lines.append(
            FieldOutcome(
                file=file,
                document=document,
                kind=of_kind.name,
                field=name,
                critical=spec.critical,
                outcome=outcome,
                confidence=None if info is None else info.confidence,
                reasons=_codes(of_kind, read, name),
                pages=read.pages,
                document_reasons=document_reasons,
            )
        )
    return lines


def score_file(
    result: FileResult,
    answers: Sequence[Answer],
    *,
    specialty: Specialty,
    file: int = 1,
) -> ScoreReport:
    """Score one file's result against its answers, both in the kinds of this specialty.

    `answers` come from `load_answers` or `check_answers`, which checked them. Each document
    found is paired with the answer it shares the most pages with. A pair of one kind has its
    fields scored. A document of another kind than its answer, or paired with none, is one
    the answers do not hold where it sits: each value in it is made up, and the document is
    wrong. An answer that no document of its kind matched was never found: each value of it
    is missed, and it is a wrong document too. A document of a kind that is read, whose
    answer nobody checked (its data is null), is left out: its fields cannot be judged.

    `file` is the file's place in its folder's listing, written on each outcome.

    Raises:
        MedstructError: a document read is of a kind the specialty does not have.
    """
    file_reasons = [reason.code for reason in result.needs_review]
    pairs = dict(_pairs(result.documents, answers))
    report = ScoreReport(
        files=1,
        documents_read=len(result.documents),
        documents_in_answers=len(answers),
        # A reason on the file sends a person to every document in it.
        documents_flagged=sum(
            1 for read in result.documents if read.needs_review or result.needs_review
        ),
        documents_extra=len(result.documents) - len(pairs),
        documents_missed=len(answers) - len(pairs),
        usage=result.usage,
        by_action=_by_action(result.steps),
        dispositions={result.disposition: 1},
        spam_holding_a_read_kind=int(
            result.disposition == "spam"
            and any(answer.kind.model is not None for answer in answers)
        ),
    )
    kinds = {of_kind.name: of_kind for of_kind in specialty.kinds}
    matched: set[int] = set()
    for d, read in enumerate(result.documents):
        of_kind = kinds.get(read.kind)
        if of_kind is None:
            raise MedstructError(f"{read.kind} is not a kind of the {specialty.name} specialty")
        a = pairs.get(d)
        # The answer's place, data and unsure fields; no place when the answers hold no
        # document of this kind here, and then every value read in it is made up.
        place: int | None = None
        data: BaseModel | None = None
        unsure: Sequence[str] = ()
        if a is None or answers[a].kind is not of_kind:
            report.wrong_kind += a is not None
        else:
            matched.add(a)
            report.documents_matched += 1
            if of_kind.model is not None and answers[a].data is None:
                continue
            place, data, unsure = a + 1, answers[a].data, answers[a].unsure
        lines = _lines(
            of_kind, read, data, unsure, file=file, document=place, file_reasons=file_reasons
        )
        report.fields += lines
        report.documents.append(
            DocumentOutcome(
                file=file,
                document=place,
                kind=read.kind,
                pages=read.pages,
                unflagged=not read.needs_review and not result.needs_review,
                wrong=place is None or any(line.critical and line.wrong for line in lines),
            )
        )
    # An answer that no document of its kind matched was never found: each value of it is
    # missed, and nobody is asked to look for it unless the file has a reason.
    for a, answer in enumerate(answers):
        if a in matched:
            continue
        never_found = Document(kind=answer.kind.name, pages=answer.pages, confidence="unread")
        report.fields += _lines(
            answer.kind,
            never_found,
            answer.data,
            answer.unsure,
            file=file,
            document=a + 1,
            file_reasons=file_reasons,
        )
        report.documents.append(
            DocumentOutcome(
                file=file,
                document=a + 1,
                kind=answer.kind.name,
                pages=answer.pages,
                unflagged=not result.needs_review,
                wrong=True,
            )
        )
    return report


def _by_action(steps: Sequence[Step]) -> dict[str, dict[str, Usage]]:
    """The requests and tokens of these steps, by action and model."""
    by_action: dict[str, dict[str, Usage]] = {}
    for step in steps:
        models = by_action.setdefault(step.action, {})
        models[step.model] = models.get(step.model, Usage()) + Usage.of([step])
    return by_action


def answers_from(result: FileResult) -> dict[str, Any]:
    """A draft answer file from a result, every field written out for a person to correct."""
    return {
        "documents": [
            {
                "kind": document.kind,
                "pages": document.pages,
                "data": document.data.model_dump(mode="json")
                if isinstance(document.data, BaseModel)
                else document.data,
                # The slot for fields the person cannot settle, shown where there are fields.
                **({"unsure": []} if document.data is not None else {}),
            }
            for document in result.documents
        ]
    }


def _write_draft(path: Path, answers: dict[str, Any]) -> bool:
    """Write a draft that only its owner can read. False when it cannot be written.

    A draft holds what the model read from a file, so it is patient data. An existing file, or
    a link where the draft would go, is never written over.
    """
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return False
    try:
        with os.fdopen(handle, "w") as file:
            file.write(json.dumps(answers, indent=2) + "\n")
    except OSError:
        # A partial draft would make the next run skip its file.
        path.unlink(missing_ok=True)
        return False
    return True


SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".gif", ".bmp", ".webp")
NO_FILE = (
    "the folder holds no file to read: no file ends in "
    f"{', '.join(SUFFIXES[:-1])} or {SUFFIXES[-1]}"
)


def _files_to_read(folder: Path) -> list[Path]:
    """The folder's files whose suffix, in any case, is one of SUFFIXES, in sorted order."""
    files = sorted(
        path for path in folder.iterdir() if path.suffix.lower() in SUFFIXES and path.is_file()
    )
    if not files:
        raise MedstructError(NO_FILE)
    # Two files with one stem would share one answer file and one draft, and so would two
    # stems that differ only in case on a folder that ignores case.
    seen: dict[str, Path] = {}
    for path in files:
        first = seen.setdefault(path.stem.lower(), path)
        if first != path:
            raise MedstructError(
                f"{first} and {path} have one stem, "
                "so they would share one answer file and one draft"
            )
    return files


def score_folder(
    reader: Reader,
    folder: Path,
    *,
    draft: bool = False,
    on_failure: Callable[[Path, MedstructError], None] | None = None,
) -> ScoreReport:
    """Read and score each file in a folder that has an answer file beside it.

    A file to read is a PDF or an image whose suffix, in any case, is one of SUFFIXES. The
    answer file of `NAME.pdf` or `NAME.png` is `NAME.answers.json`. With `draft`, a file that
    has neither an answer file nor a draft is read, and its reading is written as
    `NAME.draft.json`. A draft is never scored: a person checks it against the file, corrects
    it and renames it to `NAME.answers.json`. A file with a draft and no answer file counts as
    having no answers, and as a draft waiting.

    Every answer file is checked before any file is read. A file that fails while being read
    is counted as failed, handed with its error to `on_failure` when there is one, and the
    run goes on. The requests a failed read had sent are counted in the usage when its error
    says them (`ModelError.steps`); a request that failed reports no tokens, so the totals
    are a floor whenever a file failed.

    Raises:
        MedstructError: the folder holds no file to read, two files have one stem in any
            case, an answer file does not fit, or a draft cannot be written.
    """
    files = _files_to_read(Path(folder))
    answers = {
        path: load_answers(path.with_suffix(".answers.json"), specialty=reader.specialty)
        for path in files
        if path.with_suffix(".answers.json").exists()
    }
    report = ScoreReport()
    for number, path in enumerate(files, start=1):
        draft_file = path.with_suffix(".draft.json")
        if path not in answers and (draft_file.exists() or not draft):
            report += ScoreReport(no_answers=1, drafts_waiting=int(draft_file.exists()))
            continue
        try:
            result = reader.read(path)
        except MedstructError as error:
            if on_failure is not None:
                on_failure(path, error)
            # A read that fails on a model request says which requests it had sent.
            steps = error.steps if isinstance(error, ModelError) else []
            report += ScoreReport(
                files_failed=1,
                failed_files=[number],
                usage=Usage.of(steps),
                by_action=_by_action(steps),
            )
            continue
        if path in answers:
            report += score_file(result, answers[path], specialty=reader.specialty, file=number)
        else:
            if not _write_draft(draft_file, answers_from(result)):
                raise MedstructError(f"{draft_file} cannot be written")
            report += ScoreReport(
                no_answers=1,
                drafts_waiting=1,
                usage=result.usage,
                by_action=_by_action(result.steps),
            )
    return report
