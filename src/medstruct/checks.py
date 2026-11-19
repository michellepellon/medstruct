# The checks on a document's typed data that need no model: the value checks a field
# names, the phone check by type, and the rules a kind lists (dates, NPIs, billing codes).
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel

from medstruct.codes import CodeTable, icd9cm_codes, icd10cm_codes
from medstruct.errors import MedstructError
from medstruct.fieldnames import field_path
from medstruct.reasons import (
    CODE_NOT_LISTED,
    DIAGNOSIS_CODE_NOT_LISTED,
    FAILS_NPI_CHECK,
    FUTURE_BIRTH,
    NOT_A_DIAGNOSIS_CODE,
    PHONE_NOT_TEN_DIGITS,
    START_AFTER_END,
    Why,
)
from medstruct.result import Reason

# The kinds import this module for its value checks and rules, so it names Kind for the type
# checker only. At run time a rule reads a kind's `fields` and `groups` and needs nothing more.
if TYPE_CHECKING:
    from medstruct.kinds.base import Kind

# ICD-10-CM: a letter, a digit or an A, a letter or digit, then up to four more after an
# optional dot. The A second is for the QA chapter of fiscal year 2027 (QA0, QA0.0101 ...).
_ICD10 = re.compile(r"[A-Z][0-9A][0-9A-Z](?:\.?[0-9A-Z]{1,4})?")
# ICD-9-CM: three digits and up to two more, a V code like it, or an E code of three and one.
_ICD9 = re.compile(r"[0-9]{3}(?:\.?[0-9]{1,2})?|V[0-9]{2}(?:\.?[0-9]{1,2})?|E[0-9]{3}(?:\.?[0-9])?")

# An extension is part of the number before it, so it is taken out before numbers are found.
# A letter before it ("Fax 303...") means the x ends a word and starts no extension.
# "ext #12" and a bare "#12" are extensions too.
_EXTENSION = re.compile(r"(?:(?<![a-z])(?:extension|ext|x)\.?:?\s*#?|#)\s*[0-9]+", re.IGNORECASE)
# A ten-digit phone number by its shape: an optional +1 or 1, then three, three and four digits
# with the usual marks between. Two numbers set apart only by a space or a line break are two
# matches, since each is found by its shape and not by where the digits stop.
_PHONE_SHAPE = re.compile(
    r"(?<![0-9])(?:\+?1[\s.-]*)?(?:\([0-9]{3}\)|[0-9]{3})[\s.-]*[0-9]{3}[\s.-]*[0-9]{4}(?![0-9])"
)
# What is left once those are taken out: digits with the marks a phone number has between them.
_DIGIT_RUN = re.compile(r"[0-9][0-9\s().+-]*")
# A run with fewer digits than this, such as the 2 of "Line 2", is no attempt at a number.
_SHORTEST_PHONE_RUN = 4


def bare_id(value: str) -> str:
    """The letters and digits of an id or a code, upper case, with every other mark left out:
    the form in which one is checked here and compared between reads."""
    return "".join(c for c in value.upper() if c.isalnum())


def npi_is_valid(text: str) -> bool:
    """Whether a number is a valid NPI: ten digits, the last a check digit of the first nine.

    The check digit is the Luhn digit of the first nine with the prefix 80840. Spaces, dashes
    and other marks between the digits are left out first.
    """
    text = bare_id(text)
    if len(text) != 10 or not text.isascii() or not text.isdigit():
        return False
    total = 24  # the Luhn sum of the prefix 80840
    for position, digit in enumerate(reversed(text[:9])):
        value = int(digit) * (2 if position % 2 == 0 else 1)
        total += value - 9 if value > 9 else value
    return (10 - total % 10) % 10 == int(text[9])


def diagnosis_code_fault(text: str) -> Why | None:
    """What is wrong with a diagnosis code, or None when nothing is found.

    A code of neither the ICD-10 nor the ICD-9 form is not a diagnosis code. A code is looked
    up in the list of each system whose form it has: one of the ICD-10 form in the ICD-10-CM
    list of fiscal year 2026 or 2027, one of the ICD-9 form in the ICD-9-CM list of version 32.
    A code without a dot can have both forms, and passes when either list has it. Case and the
    dot are set aside for the lookup. A code in no list it can belong to is not listed; no code
    is excused by its form alone.

    It cannot catch a misread that lands on another code that exists, in either list, and the
    ICD-9 list adds to those. Measured on 2026-11-17: of the one-digit misreads of the 2,291
    ICD-10-CM codes that also have the ICD-9 form, written without the dot, 8,431 are ICD-9
    codes; and 4,493 ICD-10-CM codes become an ICD-9 code when their first letter is read as a
    digit that looks like it (S as 5, Z as 2). Only a second witness, such as a verifying read,
    catches these. It wrongly flags an ICD-10-CM code retired before October 2025 on a document
    written before then, and a code newer than the list: one added in a mid-year update, or in
    a fiscal year after 2027.
    """
    code = text.strip().upper()
    icd10, icd9 = _ICD10.fullmatch(code), _ICD9.fullmatch(code)
    if not (icd10 or icd9):
        return NOT_A_DIAGNOSIS_CODE
    bare = bare_id(code)
    if (icd10 and bare in icd10cm_codes()) or (icd9 and bare in icd9cm_codes()):
        return None
    return DIAGNOSIS_CODE_NOT_LISTED


def _has_a_bad_phone_number(text: str) -> bool:
    """Whether a phone field holds a run of digits that is not a ten-digit number.

    Extensions are taken out first, then every number of the right shape; a run of digits
    left over counts when it is long enough to be meant as a phone number.
    """
    rest = _PHONE_SHAPE.sub(" ", _EXTENSION.sub(" ", text))
    runs = ["".join(c for c in found.group() if c.isdigit()) for found in _DIGIT_RUN.finditer(rest)]
    return any(len(digits) >= _SHORTEST_PHONE_RUN for digits in runs)


# A document's data is read by path, so the type of what a path holds is known only from the
# kind's field list. Holders and values are therefore typed Any.


def _leaf(path: str) -> str:
    """The last part of a path: the field's own name in the object that holds it."""
    return path.rpartition(".")[2]


def _holders(kind: Kind, data: BaseModel, path: str) -> list[tuple[int, Any]]:
    """The objects that hold a path's leaf, each with its item number (0 outside a list)."""
    *parents, _ = path.split(".")
    if not parents:
        return [(0, data)]
    found = getattr(data, parents[0])
    if parents[0] in kind.groups:
        return list(enumerate(found, start=1))
    return [] if found is None else [(0, found)]


def _values(kind: Kind, data: BaseModel, path: str) -> list[tuple[int, Any]]:
    """Each value at a path that is filled, with its item number."""
    leaf = _leaf(path)
    return [
        (item, getattr(holder, leaf))
        for item, holder in _holders(kind, data, path)
        if getattr(holder, leaf) is not None
    ]


class ValueCheck(NamedTuple):
    """A check on one field's own value: the field type it reads, and what it finds wrong with
    a value, as the one reason to give, or None when nothing is wrong."""

    field_type: str
    fault: Callable[[Any, date], Why | None]


# Each check a FieldSpec can name, by its name. A check is given the value and today.
VALUE_CHECKS: dict[str, ValueCheck] = {
    "npi": ValueCheck(
        "id", lambda number, today: None if npi_is_valid(number) else FAILS_NPI_CHECK
    ),
    "diagnosis_code": ValueCheck("code", lambda code, today: diagnosis_code_fault(code)),
    "birth_date": ValueCheck("date", lambda born, today: None if born <= today else FUTURE_BIRTH),
}


def _in_one_object(*paths: str) -> None:
    """Refuse paths that do not sit side by side in one object, as a rule reads them."""
    if len({path.rpartition(".")[0] for path in paths}) > 1:
        raise ValueError(f"{' and '.join(paths)} are not in one object")


def _flag(kind: Kind, path: str, item: int, why: Why) -> Reason:
    """The reason about one field of a document, critical when the field is."""
    return why.about(field_path(path, item), critical=kind.fields[path].critical)


@dataclass(frozen=True)
class StartNotAfterEnd:
    """A start date that must not fall after its end date. The reason names the start."""

    start: str
    end: str

    def __post_init__(self) -> None:
        _in_one_object(self.start, self.end)

    @property
    def paths(self) -> tuple[str, ...]:
        return (self.start, self.end)

    def reasons(
        self, kind: Kind, data: BaseModel, *, today: date, code_table: CodeTable | None
    ) -> Iterator[Reason]:
        for item, holder in _holders(kind, data, self.start):
            begins, ends = getattr(holder, _leaf(self.start)), getattr(holder, _leaf(self.end))
            if begins is not None and ends is not None and begins > ends:
                yield _flag(kind, self.start, item, START_AFTER_END)


@dataclass(frozen=True)
class NpiWhenLabelled:
    """A number checked as an NPI only when the label printed beside it says NPI."""

    number: str
    label: str

    def __post_init__(self) -> None:
        _in_one_object(self.number, self.label)

    @property
    def paths(self) -> tuple[str, ...]:
        return (self.number, self.label)

    def reasons(
        self, kind: Kind, data: BaseModel, *, today: date, code_table: CodeTable | None
    ) -> Iterator[Reason]:
        for item, holder in _holders(kind, data, self.number):
            number, label = getattr(holder, _leaf(self.number)), getattr(holder, _leaf(self.label))
            called_npi = label is not None and "npi" in label.lower()
            if number is not None and called_npi and not npi_is_valid(number):
                yield _flag(kind, self.number, item, FAILS_NPI_CHECK)


def _beside(holder: Any, path: str | None) -> Any:
    """The value at a path's leaf in this holder, or None when there is no such path."""
    return None if path is None else getattr(holder, _leaf(path))


def _single(kind: Kind, data: BaseModel, path: str | None) -> Any:
    """The value at a path outside any list, or None when there is no such path or value."""
    if path is None:
        return None
    holders = _holders(kind, data, path)
    return _beside(holders[0][1], path) if holders else None


@dataclass(frozen=True)
class CodeInTable:
    """A billing code that must be in the specialty's code table on the dates of its line.

    `code` is the code's path. The date paths are optional. The dates checked are the line's
    start, and its end when one is printed. A line without a start takes the period's start,
    else today; a line without an end takes the period's end. So with no date paths, each
    code must be listed today. The line's dates sit beside its code; the period is one object
    outside any list, and a kind whose period sits inside a list is refused when it is built.
    Without a code table, nothing is checked.
    """

    code: str
    start: str | None = None
    end: str | None = None
    period_start: str | None = None
    period_end: str | None = None

    def __post_init__(self) -> None:
        _in_one_object(*(p for p in (self.code, self.start, self.end) if p))
        _in_one_object(*(p for p in (self.period_start, self.period_end) if p))

    @property
    def paths(self) -> tuple[str, ...]:
        given = (self.code, self.start, self.end, self.period_start, self.period_end)
        return tuple(path for path in given if path)

    @property
    def single(self) -> tuple[str, ...]:
        """The period's paths. Each is read as one value, where a list may hold many."""
        return tuple(path for path in (self.period_start, self.period_end) if path)

    def reasons(
        self, kind: Kind, data: BaseModel, *, today: date, code_table: CodeTable | None
    ) -> Iterator[Reason]:
        if code_table is None:
            return
        period_start = _single(kind, data, self.period_start)
        period_end = _single(kind, data, self.period_end)
        for item, line in _holders(kind, data, self.code):
            code = getattr(line, _leaf(self.code))
            if code is None:
                continue
            start = _beside(line, self.start) or period_start or today
            end = _beside(line, self.end) or period_end
            dates = [start] if end is None else [start, end]
            if not all(code_table.lists(code, on) for on in dates):
                yield _flag(kind, self.code, item, CODE_NOT_LISTED)


def run_checks(
    kind: Kind, data: BaseModel, *, today: date, code_table: CodeTable | None
) -> list[Reason]:
    """The reasons the checks find in a document's data. No value is changed.

    Each field gets the value check its FieldSpec names, and each phone field the phone
    check; then each of the kind's rules runs. `code_table` is the specialty's table of
    billing codes, or None when it has none.

    Raises:
        MedstructError: a rule of the kind raised an error. The message names the kind and
            the rule's class, and nothing that was read.
    """
    reasons: list[Reason] = []
    for path, spec in kind.fields.items():
        if spec.check is not None:
            check = VALUE_CHECKS[spec.check]
            for item, value in _values(kind, data, path):
                if (why := check.fault(value, today)) is not None:
                    reasons.append(_flag(kind, path, item, why))
        if spec.type == "phone":
            reasons += [
                _flag(kind, path, item, PHONE_NOT_TEN_DIGITS)
                for item, text in _values(kind, data, path)
                if _has_a_bad_phone_number(text)
            ]
    for rule in kind.rules:
        found: list[Reason] | None
        try:
            found = list(rule.reasons(kind, data, today=today, code_table=code_table))
        except Exception:  # noqa: BLE001 - see below
            # The catch is broad because a rule may be the adopter's code, which may raise
            # anything, when called or while it yields. The error may hold what was read, so
            # it is dropped, and the library's own error is raised after the handler, where
            # it carries no trace of it.
            found = None
        if found is None:
            raise MedstructError(
                f"the rule {type(rule).__name__} of the kind {kind.name} raised an error"
            )
        reasons += found
    return reasons
