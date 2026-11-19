# Compares the first read of a document's critical fields with every verifying read,
# field by field and list by list: each must report all it was asked, and all must agree.
from collections.abc import Sequence
from dataclasses import dataclass, field

from medstruct.fieldnames import field_path
from medstruct.kinds import Kind
from medstruct.reasons import (
    FITS_NO_FIELD,
    ITEM_COUNTS_DIFFER,
    MODEL_UNSURE,
    NOT_REPORTED,
    READ_TWICE,
    READS_DISAGREE,
)
from medstruct.result import ReadStatus, Reason
from medstruct.wire import (
    Entry,
    Reading,
    entry_status,
    is_unsure,
    placed_entries,
    read_twice,
    tidy,
)


def _value(entries: list[Entry] | None) -> str | None:
    """The text of a place's counting entry, or None when it has no value: no entry, or a
    blank or illegible one."""
    if entries is None or entry_status(entries[0]) != "read":
        return None
    return entries[0].value.strip()


def _agree(one: str | None, two: str | None, field_type: str) -> bool:
    """Whether two reads of a field agree: both without a value, or equal once tidied."""
    if one is None or two is None:
        return one is None and two is None
    return tidy(one, field_type) == tidy(two, field_type)


def _count(group: str, reading: Reading, places: dict[tuple[str, int], list[Entry]]) -> int:
    """How many items a read saw in a list: its groups entry, else its highest item number."""
    for counted in reading.groups:
        if counted.path == group:
            return counted.count
    return max((item for path, item in places if path.split(".")[0] == group), default=0)


@dataclass(frozen=True)
class Other:
    """A verifying read of a field that differs from the first: which verifying reading it is,
    counting from 0, what it found, and its value when it read one. The value is page text, so
    printing leaves it out."""

    verifier: int
    status: ReadStatus
    value: str | None = field(repr=False)


@dataclass
class Comparison:
    """What the readings say of one another, field by field.

    `reasons` names each list whose count differs, each field the reads disagree on and each
    field or list a reading did not report, then each verifying reading's own doubt. `others`
    holds, for each field the reads disagree on, every verifying read that differs from the
    first. `illegible` names each field a verifying reading finds illegible where no read has a
    value. `pages` gives the page of every field named in those that some reading has an entry
    for: the first read's entry, else a verifying read's; for a verifying read's own doubt,
    its entry.
    """

    reasons: list[Reason] = field(default_factory=list)
    others: dict[str, list[Other]] = field(default_factory=dict)
    illegible: set[str] = field(default_factory=set)
    pages: dict[str, int] = field(default_factory=dict)


def compare_readings(
    kind: Kind, first: Reading, verifying: Sequence[Reading], *, paths: Sequence[str]
) -> Comparison:
    """Compare the first reading of the fields in these paths with each verifying reading.

    All must agree. A list whose item count differs in any reading gets item_counts_differ,
    and nothing more is asked of it. A field where any verifying reading differs from the
    first (another value, or nothing where one read found something) gets reads_disagree.

    Each reading, the first one too, must report what it was asked: an entry for each path
    outside a list, a count for each list that holds one of the paths, and, for each item it
    counts there, an entry for each path of the list. What any reading leaves out gets
    not_reported, once: the field, or the list when its count is missing. A read that says
    nothing of a field has not said it looked, so its silence confirms nothing. Two reads that
    both report a field blank still agree.

    A verifying reading's own doubt is a reason of its own: unsure gives model_unsure, and two
    entries for one field that do not say the same give read_twice, by the rule the first
    read is held to (`wire.read_twice`), so a reading that contradicts itself confirms
    nothing. Illegible, where no reading has a value, makes the field illegible. An entry of a
    verifying reading that fits no field gives fits_no_field.
    """
    readings = [first, *verifying]
    every_placed = [placed_entries(kind, reading, paths=paths) for reading in readings]
    (first_places, _), *placed = every_placed
    lists = [g for g in kind.groups if any(path.startswith(f"{g}.") for path in paths)]
    counts = {
        group: [
            _count(group, reading, places)
            for reading, (places, _) in zip(readings, every_placed, strict=True)
        ]
        for group in lists
    }
    skipped = {group for group in lists if len(set(counts[group])) > 1}
    found = Comparison(
        reasons=[ITEM_COUNTS_DIFFER.about(g, critical=True) for g in lists if g in skipped]
    )

    order = {path: index for index, path in enumerate(paths)}
    every = set(first_places).union(*(places for places, _ in placed))
    compared = sorted(
        (place for place in every if place[0].split(".")[0] not in skipped),
        key=lambda place: (order[place[0]], place[1]),
    )
    for place in compared:
        name = field_path(*place)
        one = _value(first_places.get(place))
        field_type = kind.fields[place[0]].type
        for verifier, (places, _) in enumerate(placed):
            two = _value(places.get(place))
            if not _agree(one, two, field_type):
                status = entry_status(places[place][0]) if place in places else "blank"
                found.others.setdefault(name, []).append(Other(verifier, status, two))
        if name in found.others:
            found.reasons.append(READS_DISAGREE.about(name, critical=True))
            held = [first_places.get(place)] + [places.get(place) for places, _ in placed]
            found.pages[name] = next(entries[0].page for entries in held if entries)

    for places, misfit in placed:
        for place, entries in places.items():
            if place[0].split(".")[0] in skipped:
                continue
            name = field_path(*place)
            # Where no read disagrees, a verifying read without a value means the first has
            # none either, so a field it finds illegible no read could make out.
            if entry_status(entries[0]) == "illegible" and name not in found.others:
                found.illegible.add(name)
                found.pages.setdefault(name, entries[0].page)
            doubts = [
                (MODEL_UNSURE, is_unsure(entries)),
                (READ_TWICE, read_twice(entries, kind.fields[place[0]].type)),
            ]
            for why, doubted in doubts:
                if doubted:
                    found.reasons.append(why.about(name, critical=True))
                    found.pages.setdefault(name, entries[0].page)
        if misfit:
            found.reasons.append(FITS_NO_FIELD.about())

    # What a reading was asked and left out. No reading holds an entry for an item above its
    # number of entries, so no item past the longest reading is walked, whatever a count says;
    # the first read's own check of its count against its items has named such a list already.
    most_items = max(len(reading.entries) for reading in readings)
    # Each field or list left out, once, with the page of a reading that did report it.
    left_out: dict[str, int | None] = {}
    for path in paths:
        group = path.split(".")[0]
        if group not in kind.groups:
            items = [0]
        elif group in skipped:
            continue
        else:
            if any(all(g.path != group for g in reading.groups) for reading in readings):
                left_out[group] = None
            items = list(range(1, min(counts[group][0], most_items) + 1))
        for item in items:
            place = (path, item)
            reported = [places[place][0].page for places, _ in every_placed if place in places]
            if len(reported) < len(readings):
                left_out[field_path(path, item)] = reported[0] if reported else None
    for name, page in left_out.items():
        found.reasons.append(NOT_REPORTED.about(name, critical=True))
        if page is not None:
            found.pages.setdefault(name, page)
    return found
