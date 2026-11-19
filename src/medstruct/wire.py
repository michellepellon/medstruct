# The wire format: the JSON schemas a vision model answers in, the conversion of a
# reading into a kind's typed data, and the form in which two reads of a field compare.
import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, get_args

from pydantic import BaseModel, ConfigDict, Field

from medstruct.checks import bare_id
from medstruct.errors import MedstructError
from medstruct.fieldnames import field_path
from medstruct.kinds import Kind
from medstruct.kinds.base import choice_form, choice_words
from medstruct.reasons import (
    CENTURY_IN_DOUBT,
    COUNT_AND_ITEMS_DIFFER,
    EMPTY_ITEM,
    FITS_NO_FIELD,
    MODEL_UNSURE,
    NOT_CONVERTED,
    READ_TWICE,
)
from medstruct.result import ReadStatus, Reason

# A two-digit year that the rule places this many years before today or more is in doubt.
_CENTURY_DOUBT_YEARS = 80


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    """A closed object schema in which every property is required."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _list_of(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


def _enum(values: Sequence[str]) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


_INTEGER = {"type": "integer"}
_BOOLEAN = {"type": "boolean"}
_STRING = {"type": "string"}


def sort_schema(kinds: Sequence[str]) -> dict[str, Any]:
    """The schema of a sort answer, in which a part's kind is one of these names."""
    return _object(
        {
            "pages": _list_of(
                _object(
                    {
                        "page": _INTEGER,
                        "turn": {"type": "integer", "enum": [0, 90, 180, 270]},
                        "blank": _BOOLEAN,
                        "parts": _list_of(
                            _object(
                                {
                                    "kind": _enum(kinds),
                                    "starts_document": _BOOLEAN,
                                    "title": _STRING,
                                    "summary": _STRING,
                                }
                            )
                        ),
                    }
                )
            )
        }
    )


def read_schema(kind: Kind, *, paths: Sequence[str]) -> dict[str, Any]:
    """The schema of a reading of one document of this kind, limited to these paths."""
    return _object(
        {
            "fields": _list_of(
                _object(
                    {
                        "path": _enum(paths),
                        "item": _INTEGER,
                        "value": _STRING,
                        "page": _INTEGER,
                        "handwritten": _BOOLEAN,
                        "sure": _BOOLEAN,
                        "status": _enum(list(get_args(ReadStatus))),
                    }
                )
            ),
            "groups": _list_of(_object({"path": _enum(list(kind.groups)), "count": _INTEGER})),
        }
    )


class _Wire(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)


class Entry(_Wire):
    """One field as the model read it. Its value is page text, so repr leaves it out."""

    path: str
    item: int
    value: str = Field(repr=False)
    page: int
    handwritten: bool
    sure: bool
    status: ReadStatus


class GroupCount(_Wire):
    """How many items the model saw in one list."""

    path: str
    count: int


class Reading(_Wire):
    """The model's answer for one document. The wire calls the entries `fields`."""

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)

    entries: list[Entry] = Field(alias="fields")
    groups: list[GroupCount]


# Dates.

_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

_SLASHED = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4}|[0-9]{2})")
_ISO = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_LONG = re.compile(r"(?:([a-z]+), )?([a-z]+) ([0-9]{1,2}), ([0-9]{4})")
_SHORT = re.compile(r"([a-z]{3}) ([0-9]{1,2}) ([0-9]{4})")


def _full_year(digits: str, today: date) -> int:
    """A year as printed. Two digits mean the latest such year at most one year after today."""
    year = int(digits)
    if len(digits) == 4:
        return year
    limit = today.year + 1
    return limit - (limit - year) % 100


def _far_back_two_digit_year(text: str, value: date, today: date) -> bool:
    """Whether a date was printed with a two-digit year and placed 80 or more years back."""
    found = _SLASHED.fullmatch(text.strip().lower())
    if found is None or len(found.group(3)) != 2:
        return False
    # Compared as (year, month, day), so a February 29 needs no special case.
    limit = (today.year - _CENTURY_DOUBT_YEARS, today.month, today.day)
    return (value.year, value.month, value.day) <= limit


def _make_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_date(text: str, *, today: date) -> date | None:
    """A date in one of the eight printed forms, or None.

    The forms: MM/DD/YYYY, M/D/YYYY, M/D/YY, MM/DD/YY, YYYY-MM-DD, Month D, YYYY,
    Weekday, Month D, YYYY and Mon D YYYY. Names are English, in any case. A weekday that
    does not fall on the date, or a date that does not exist, gives None. `today` only
    places a two-digit year; where that lands 80 or more years back, the date is still
    given, and the conversion marks the field doubtful.
    """
    text = text.strip().lower()
    if found := _SLASHED.fullmatch(text):
        month, day, year = found.groups()
        return _make_date(_full_year(year, today), int(month), int(day))
    if found := _ISO.fullmatch(text):
        year, month, day = found.groups()
        return _make_date(int(year), int(month), int(day))
    if found := _LONG.fullmatch(text):
        weekday, month, day, year = found.groups()
        if month not in _MONTHS or (weekday is not None and weekday not in _WEEKDAYS):
            return None
        result = _make_date(int(year), _MONTHS.index(month) + 1, int(day))
        if result and weekday is not None and _WEEKDAYS[result.weekday()] != weekday:
            return None
        return result
    if found := _SHORT.fullmatch(text):
        month, day, year = found.groups()
        short_months = [name[:3] for name in _MONTHS]
        if month not in short_months:
            return None
        return _make_date(int(year), short_months.index(month) + 1, int(day))
    return None


# Converting one entry.

# A value as a kind's model stores it.
Stored = str | date | int | Decimal

_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]*)?|\.[0-9]+")
# Commas only between groups of three digits before the decimal point. A comma anywhere
# else ("1,5", "12,00") could mean another number, so such a text is not read as one.
_GROUPED_NUMBER = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]*)?")


def parse_number(text: str) -> int | Decimal | None:
    """Digits with at most one decimal point, commas only in thousands places. Never a float.

    The text may begin with one currency sign (any of Unicode's, such as $), with or without
    a space after it; the sign is set aside. A fee is often copied with it.
    """
    text = text.strip()
    if text and unicodedata.category(text[0]) == "Sc":
        text = text[1:].lstrip()
    if _GROUPED_NUMBER.fullmatch(text):
        text = text.replace(",", "")
    elif not _NUMBER.fullmatch(text):
        return None
    if "." in text:
        return Decimal(text)
    try:
        return int(text)
    except ValueError:  # more digits than Python converts to an int
        return None


# How the marks of a text are compared. Every dash counts as one hyphen: an en dash, an em
# dash, a figure dash and a minus sign are written and read for one another.
_DASHES = str.maketrans(dict.fromkeys("\u2013\u2014\u2012\u2212", "-"))
_MARK = r"(?:[^\w\s]|_)"
# One mark between two digits, with any spaces around it ("1 - 5").
_SPACED_MARK = re.compile(rf"(?<=\d)\s*({_MARK})\s*(?=\d)")
# A mark that is part of a number, where a different mark, or none, is a different value: one
# between two digits ("1.5", "1-5", "3/4", "10:30"), or a point or a hyphen that opens a number
# at the start of the text or after a space (".5", "-5").
_IN_A_NUMBER = rf"(?<=\d){_MARK}(?=\d)|(?<![^\s])[.-](?=\d)"
# Any other punctuation mark.
_PUNCTUATION = re.compile(rf"(?!{_IN_A_NUMBER}){_MARK}")


def tidy(value: str, field_type: str) -> str:
    """The form in which two reads of a field of this type are compared."""
    if field_type in ("id", "code", "ssn"):
        return bare_id(value)
    if field_type == "date":
        # Only the comparison needs today: both sides place a two-digit year the same way.
        parsed = parse_date(value, today=date.today())
        return parsed.isoformat() if parsed else " ".join(value.split())
    if field_type == "number":
        # Equal numbers agree however they are printed ("1.50" and "1.5"). A text that does not
        # read as a number keeps its own form, so it never agrees with one.
        number = parse_number(value)
        if number is None:
            return value.strip()
        return format(number.normalize(), "f") if isinstance(number, Decimal) else str(number)
    if field_type == "choice":
        return choice_form(value)
    if field_type == "phone":
        digits = "".join(c for c in value if c.isdigit())
        return digits[1:] if len(digits) == 11 and digits[0] == "1" else digits
    # Punctuation becomes a space, so "Ortiz, Maya" matches "Ortiz Maya". A mark that is part
    # of a number stays, without the spaces around it, so "1.5", "1-5" and "1 5" all differ,
    # ".5" differs from "5", and "1 - 5" matches "1-5".
    text = _SPACED_MARK.sub(r"\1", value.lower().translate(_DASHES))
    return " ".join(_PUNCTUATION.sub(" ", text).split())


def _converted(text: str, field_type: str, words: Sequence[str], today: date) -> Stored | None:
    """The value to store for a read text, or None when it cannot be converted. `words` are
    the field's choice words, when it is a choice."""
    if field_type == "date":
        return parse_date(text, today=today)
    if field_type == "number":
        return parse_number(text)
    if field_type == "choice":
        word = choice_form(text)
        return word if word in words else None
    return text.strip()


def _plain(value: Stored) -> str:
    """A stored value written out plainly, to compare with the text as it came."""
    return value.isoformat() if isinstance(value, date) else str(value)


class _Read:
    """One entry once converted: its status, the value to store, and what to note."""

    def __init__(self, entry: Entry, field_type: str, words: Sequence[str], today: date):
        self.entry = entry
        self.status = entry_status(entry)
        self.value: Stored | None = None
        self.printed: str | None = None
        self.failed = False
        self.far_back = False
        if self.status == "read":
            self.value = _converted(entry.value, field_type, words, today)
            self.failed = self.value is None
            if self.value is None or _plain(self.value) != entry.value:
                self.printed = entry.value
            if isinstance(self.value, date):
                self.far_back = _far_back_two_digit_year(entry.value, self.value, today)


@dataclass(frozen=True)
class Noted:
    """What a read says of one field it noted, beside the value: the page it gave, whether the
    value is handwritten, the text as printed when the stored value is written another way or
    could not be converted, and the one thing a single read knows of how far to trust the
    field: whether it is there and could not be made out. `printed` is page text, so printing
    leaves it out."""

    page: int
    handwritten: bool = False
    printed: str | None = field(default=None, repr=False)
    illegible: bool = False


def entry_status(entry: Entry) -> ReadStatus:
    """An entry's status, where a read entry with no text after trimming counts as blank."""
    if entry.status == "read" and not entry.value.strip():
        return "blank"
    return entry.status


def read_twice(entries: Sequence[Entry], field_type: str) -> bool:
    """Whether a reading gives one field more than once and does not say the same each time.

    The first entry counts. Another differs from it when its status differs (a value beside
    none, or blank beside illegible), or when both hold a value and the two differ in the
    form in which reads are compared (`tidy`). The first read and a verifying read are held
    to this one rule.
    """
    first, *others = entries
    status = entry_status(first)
    return any(
        entry_status(other) != status
        or (status == "read" and tidy(other.value, field_type) != tidy(first.value, field_type))
        for other in others
    )


def is_unsure(entries: Sequence[Entry]) -> bool:
    """Whether the model is unsure of a place, from all of its entries, not only the first.

    A blank entry marked unsure counts: the model is not sure the field is absent.
    """
    return any(not entry.sure for entry in entries)


def _place(
    kind: Kind, entry: Entry, asked: Collection[str], most_items: int
) -> tuple[str, int] | None:
    """The path and item number an entry belongs at, or None when it fits no field."""
    # A reading of E entries cannot need an item number above E, so a larger one fits no field
    # and builds no empty rows.
    if entry.path not in asked:
        return None
    if entry.path.split(".")[0] not in kind.groups:
        return entry.path, 0
    return (entry.path, entry.item) if 1 <= entry.item <= most_items else None


def placed_entries(
    kind: Kind, reading: Reading, *, paths: Sequence[str]
) -> tuple[dict[tuple[str, int], list[Entry]], bool]:
    """A reading's entries grouped by the path and item number they belong at.

    Only the paths asked for are placed: an entry for any other path fits no field, even one
    the kind has. Each place keeps its entries in reading order; the first is the one that
    counts. The second value is true when any entry fits no field.
    """
    asked = set(paths) & kind.fields.keys()
    places: dict[tuple[str, int], list[Entry]] = {}
    misfit = False
    for entry in reading.entries:
        place = _place(kind, entry, asked, len(reading.entries))
        if place is None:
            misfit = True
        else:
            places.setdefault(place, []).append(entry)
    return places, misfit


def _store(data: dict[str, Any], kind: Kind, path: str, item: int, value: Stored | None) -> None:
    """Put one entry's value into nested data.

    In a list, the row is built whether or not the entry holds a value, so the list is as long
    as its highest item number. An object outside a list is built only for a value: with none
    under it, it stays as the model defaults it, null, whatever entries name its fields.
    """
    head, *rest = path.split(".")
    if head in kind.groups:
        items = data.setdefault(head, [])
        while len(items) < item:
            items.append({})
        target = items[item - 1]
    elif value is None:
        return
    elif rest:
        target = data.setdefault(head, {})
    else:
        target = data
    if value is not None:
        target[rest[-1] if rest else head] = value


def to_document_data(
    kind: Kind, reading: Reading, *, today: date, paths: Sequence[str]
) -> tuple[BaseModel, dict[str, Noted], list[Reason]]:
    """Build a kind's typed data from a reading of the paths asked for.

    An entry for a path that was not asked for fits no field and is not stored. Returns the
    data, what the reading says of each field it noted, and the reasons a person should look
    at any field. A blank field is noted only when a reason names it. How far a field can be
    trusted is not decided here: that takes every reason and every read. Every value is
    converted before the model is built, so building it cannot fail on a value from the page.

    Raises:
        ValueError: the kind has no model.
        MedstructError: the kind's model refuses the data, as a validator of an adopter's own
            may. The message names the kind and nothing that was read.
    """
    if kind.model is None:
        raise ValueError(f"{kind.name} has no model, so a reading of it cannot become data")
    first: dict[tuple[str, int], _Read] = {}
    disagreed: set[tuple[str, int]] = set()
    unsure: set[tuple[str, int]] = set()
    places, misfit = placed_entries(kind, reading, paths=paths)
    for place, entries in places.items():
        spec = kind.fields[place[0]]
        first[place] = _Read(entries[0], spec.type, choice_words(kind, place[0]), today)
        if read_twice(entries, spec.type):
            disagreed.add(place)
        if is_unsure(entries):
            unsure.add(place)

    data: dict[str, Any] = {}
    fields: dict[str, Noted] = {}
    reasons: list[Reason] = []
    for (path, item), read in first.items():
        spec = kind.fields[path]
        name = field_path(path, item)
        _store(data, kind, path, item, read.value)
        if read.status == "blank" and (path, item) not in disagreed | unsure:
            continue
        doubts = [
            (NOT_CONVERTED, read.failed),
            (CENTURY_IN_DOUBT, read.far_back),
            (MODEL_UNSURE, (path, item) in unsure),
            (READ_TWICE, (path, item) in disagreed),
        ]
        reasons += [
            why.about(name, critical=spec.critical, type=spec.type)
            for why, found in doubts
            if found
        ]
        fields[name] = Noted(
            page=read.entry.page,
            handwritten=read.entry.handwritten,
            printed=read.printed,
            illegible=read.status == "illegible",
        )
    reasons += _list_reasons(kind, reading, places, data, set(paths))
    if misfit:
        reasons.append(FITS_NO_FIELD.about())
    try:
        built = kind.model.model_validate(data)
    except Exception:  # noqa: BLE001 - see below
        # The catch is broad because the model's validators are the adopter's code, which may
        # raise anything, and pydantic wraps only some of it. The error may hold what was
        # read, so it is dropped, and the library's own error is raised after the handler,
        # where it carries no trace of it.
        built = None
    if built is None:
        raise MedstructError(f"the data read for a {kind.name} does not fit its model")
    return built, fields, reasons


def _list_reasons(
    kind: Kind,
    reading: Reading,
    places: dict[tuple[str, int], list[Entry]],
    data: dict[str, Any],
    asked: Collection[str],
) -> list[Reason]:
    """Where a reading disagrees with itself about a list.

    A list whose stated count differs from the rows built from its entries gets a reason, and
    so does a list with a row in which nothing was read and nothing is illegible, such as the
    row a skipped item number leaves. Each is critical when the list holds a critical field
    among those asked.
    """
    # A row with an illegible entry is not empty: something is written there, and the field
    # says it cannot be read.
    filled_rows = {
        (path.split(".")[0], item)
        for (path, item), entries in places.items()
        if any(entry_status(entry) != "blank" for entry in entries)
    }
    reasons = []
    for group in kind.groups:
        critical = any(kind.fields[path].critical for path in asked if path.startswith(f"{group}."))
        rows = len(data.get(group, []))
        if any(stated.count != rows for stated in reading.groups if stated.path == group):
            reasons.append(COUNT_AND_ITEMS_DIFFER.about(group, critical=critical))
        if any((group, item) not in filled_rows for item in range(1, rows + 1)):
            reasons.append(EMPTY_ITEM.about(group, critical=critical))
    return reasons
