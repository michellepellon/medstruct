# The types a read returns: a file result with its source, setup, pages, documents, steps.
# Printing one, by repr, str or a pretty printer, shows kinds and counts, never values.
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SerializeAsAny
from pydantic.json_schema import SkipJsonSchema


class _Result(BaseModel):
    # A validation error leaves out the input, which can be text from a page. The published
    # schema marks as required every field the library always writes.
    model_config = ConfigDict(
        hide_input_in_errors=True, json_schema_serialization_defaults_required=True
    )


# A duration, kept to the millisecond however a result is built, so it prints one way.
Seconds = Annotated[float, AfterValidator(lambda seconds: round(seconds, 3))]
# A page's ink, kept to five decimal places however a result is built.
Ink = Annotated[float, AfterValidator(lambda ink: round(ink, 5))]


class ReadBackData(dict[str, Any]):
    """A document's data as read back from JSON, where the kind's model is not known.

    It compares, indexes and dumps as the dict it is. Printing it, by repr, str or a pretty
    printer, shows how many fields are filled, never a value, as a kind's model does. Every
    object inside it, alone or as an item of a list, is one too, so no part of it prints a
    value.
    """

    def __init__(self, data: Mapping[str, Any]):
        super().__init__({name: _read_back(value) for name, value in data.items()})

    def _filled(self) -> str:
        filled = sum(1 for value in self.values() if value is not None and value != [])
        return f"{filled} of {len(self)} fields filled"

    def __repr__(self) -> str:
        return f"Data({self._filled()})"

    __str__ = __repr__

    def __rich_repr__(self) -> Iterator[str]:
        yield self._filled()

    def __pretty__(self, fmt: Any, **kwargs: Any) -> Iterator[str]:
        yield repr(self)


def _read_back(value: Any) -> Any:
    """A value of read-back data, with each object in it, or in a list in it, made one that
    prints no value."""
    if isinstance(value, dict):
        return ReadBackData(value)
    if isinstance(value, list):
        return [_read_back(item) for item in value]
    return value


class Reason(_Result):
    """Why a person should look at a file, a document or one field."""

    code: str = Field(
        description=(
            "A short, stable name for the reason, such as reads_disagree. A program acts on "
            "the code; the sentence in `reason` is for a person to read."
        )
    )
    field: str | None = Field(
        default=None,
        description=(
            "The field to look at: its dotted path, with a list item's number after the "
            "list's name (services.2.code), or a list's name alone for the whole list. Null "
            "when the reason is about the document or the file as a whole."
        ),
    )
    reason: str = Field(description="Why, in plain words. It never quotes the page.")
    critical: bool = Field(
        default=False,
        description=(
            "True when the field is one that must be right. A reason without a field (a "
            "declined read, pages left unread, a failed verifying read, an entry that fits no "
            "field) is never critical, so a caller that acts only on critical reasons must "
            "also act on every reason without a field: `Document.needs_a_person(strict=False)` "
            "applies that rule."
        ),
    )


FieldConfidence = Literal["confirmed", "single", "doubtful", "illegible"]
DocumentConfidence = Literal["confirmed", "single", "doubtful", "unread"]
Action = Literal["sort", "read", "verify"]
Outcome = Literal["answered", "declined", "cut_short", "failed"]
Disposition = Literal["spam", "unknown", "mixed", "documents"]
# What a read found for a field: a value, nothing there, or something it could not make out.
ReadStatus = Literal["read", "blank", "illegible"]
# 2.1 gave every step its `decline_category`; a result written as 2.0 has none.
SCHEMA_VERSION: Literal["2.1"] = "2.1"


class OtherRead(_Result):
    """A read of a field that did not give the stored value. Its value is page text, so
    printing it leaves the value out."""

    step: int = Field(description="The step, in `FileResult.steps`, that read it.")
    status: ReadStatus = Field(
        description=(
            "What that read found: read, a value; blank, nothing there; illegible, something "
            "there it could not make out."
        )
    )
    value: str | None = Field(
        default=None,
        repr=False,
        description="What that read found, as printed, when its status is read; else null.",
    )


class FieldInfo(_Result):
    """How one field was read from the page."""

    page: int = Field(
        description=(
            "The page of the file the value is on, counting from 1, as the model gave it. A "
            "page the read was not shown gives the reason page_not_shown."
        )
    )
    handwritten: bool = Field(default=False, description="True when the value is handwritten.")
    confidence: FieldConfidence = Field(
        description=(
            "How far the value can be trusted. confirmed: every verifying read that answered "
            "read the same value, and no reason names the field; only critical fields are "
            "verified. single: the value comes from the first read alone, and no reason names "
            "the field. doubtful: a reason in the document's needs_review names the field or "
            "its list. illegible: the field is on the page and no read could make it out; it "
            "has no value, and the document carries the reason cannot_be_read for it."
        )
    )
    # Page text, so printing a FieldInfo leaves it out.
    printed: str | None = Field(
        default=None,
        repr=False,
        description=(
            "The value as printed, when the stored value is written differently (a date "
            "stored as YYYY-MM-DD) or the text could not be converted to the field's type."
        ),
    )
    other_reads: list[OtherRead] = Field(
        default=[],
        description=(
            "Each verifying read that did not give the stored value: another value, or nothing "
            "where the first read found one. Empty when every read agrees."
        ),
    )


class Usage(_Result):
    """Model requests and tokens spent on a read. Two usages add up with `+`."""

    requests: int = Field(default=0, description="Requests sent to a model.")
    input_tokens: int = Field(default=0, description="Input tokens across those requests.")
    output_tokens: int = Field(default=0, description="Output tokens across those requests.")

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            requests=self.requests + other.requests,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )

    @classmethod
    def of(cls, steps: "Sequence[Step]") -> "Usage":
        """The totals of these steps. A request that failed reports no tokens."""
        return cls(
            requests=len(steps),
            input_tokens=sum(step.input_tokens for step in steps),
            output_tokens=sum(step.output_tokens for step in steps),
        )


class Document(_Result):
    """One document found in a file."""

    kind: str = Field(
        description="The kind of document: the name of one of the reader's specialty's kinds."
    )
    pages: list[int] = Field(description="The pages of the file the document is on, in order.")
    title: str | None = Field(default=None, description="The document's title as printed.")
    summary: str | None = Field(
        default=None, description="One sentence from the model on what the document is."
    )
    # A result read back from JSON does not know the kind's model, so its data is a dict that
    # prints no value. The schema shows the kind's model as the object it is.
    data: (
        Annotated[dict[str, Any], AfterValidator(ReadBackData)]
        | SkipJsonSchema[SerializeAsAny[BaseModel]]
        | None
    ) = Field(
        default=None,
        union_mode="left_to_right",
        description=(
            "The values read, in the format of the document's kind (`medstruct schema KIND` "
            "prints it). Null for a kind that is sorted but not read, or when the read failed."
        ),
    )
    fields: dict[str, FieldInfo] = Field(
        default={},
        description=(
            "How each field was read, by the field's dotted path. A field left blank on the "
            "page has an entry only when it is in doubt."
        ),
    )
    needs_review: list[Reason] = Field(
        default=[],
        description=(
            "Every reason a person should look at this document. Empty when none. The strict "
            "rule: a record is made without a person only when this is empty. The looser rule: "
            "only when it holds no critical reason and no reason without a field. "
            "`needs_a_person(strict=...)` applies either rule."
        ),
    )
    steps: list[int] = Field(
        default=[],
        description=(
            "The steps, in `FileResult.steps`, that read this document: its first read and "
            "each verifying read, with any request asked a second time. Empty for a kind that "
            "is sorted but not read."
        ),
    )
    verified_by: list[int] = Field(
        default=[],
        description=(
            "The steps, among `steps`, of the verifying reads whose answers were compared with "
            "the first read. A verifying read that failed, declined, was cut short or gave no "
            "answer that fits is not among them. Empty when no field was verified."
        ),
    )
    confidence: DocumentConfidence = Field(
        description=(
            "How far the document's data can be trusted. unread: data is null. doubtful: "
            "needs_review is not empty. confirmed: nothing is in doubt and at least one "
            "verifying read counted (verified_by is not empty). single: nothing is in doubt, "
            "but no verifying read counted."
        )
    )

    def needs_a_person(self, *, strict: bool = True) -> bool:
        """Whether a person must look at this document before a record is made from it.

        With `strict`, any reason needs a person. Without it, only a critical reason or a
        reason without a field does: such a reason, a failed read for one, is never critical.
        """
        if strict:
            return bool(self.needs_review)
        return any(reason.critical or reason.field is None for reason in self.needs_review)

    # Printers that read __repr_args__, as rich and devtools do, see these too.
    def __repr_args__(self) -> list[tuple[str | None, Any]]:
        return [
            ("kind", self.kind),
            ("pages", self.pages),
            ("fields", len(self.fields)),
            ("needs_review", len(self.needs_review)),
            ("confidence", self.confidence),
        ]

    def __repr__(self) -> str:
        args = ", ".join(f"{name}={value!r}" for name, value in self.__repr_args__())
        return f"Document({args})"

    __str__ = __repr__


class Source(_Result):
    """The file that was read."""

    # The caller's name for a file can hold a patient's name, so printing leaves it out.
    id: str | None = Field(
        default=None,
        repr=False,
        description="The caller's own name for the file, copied into the result as given.",
    )
    sha256: str = Field(description="The SHA-256 digest of the file's bytes, in hex.")
    size: int = Field(description="The file's size in bytes.")
    media_type: str = Field(
        description="What the file is, from its content: application/pdf, image/png, ..."
    )
    pages: int = Field(description="How many pages the file has.")


class Models(_Result):
    """The model that took each role, by its name. It cannot be changed once built."""

    model_config = ConfigDict(frozen=True)

    sort: str = Field(description="The model that sorted the pages into documents.")
    read: str = Field(description="The model that read each document the first time.")
    verify: tuple[str, ...] = Field(
        description=(
            "The models that each read the critical fields again, in order. Empty when no "
            "field was verified."
        )
    )


class Setup(_Result):
    """What read the file: the library, the specialty, the models and the settings. It cannot
    be changed once built, so results that share one cannot change it for one another."""

    model_config = ConfigDict(frozen=True)

    library: str = Field(description="The version of medstruct that read the file.")
    specialty: str = Field(description="The name of the specialty the file was read in.")
    models: Models = Field(description="The model that took each role.")
    effort: str = Field(description="The effort every request asked of its model.")
    read_ssn: bool = Field(description="False when no request asked for a Social Security number.")
    digest: str = Field(
        description=(
            "The SHA-256, in hex, of what the reader builds every request from, and each "
            "model's name: the library and schema versions, the specialty's name, each "
            "role's model name, the effort, read_ssn, the limits a page is drawn to, the "
            "specialty's billing codes, the sort's instructions and answer schema, and each "
            "read kind's instructions and answer schemas. A model's own settings, such as an "
            "adapter's token cap, are the model's and are not in it, nor are the checks a kind "
            "runs on what was read. Two results with one digest were read by models of the "
            "same names, asked the same things."
        )
    )


class PageInfo(_Result):
    """One page as the library drew it and the sort saw it."""

    number: int = Field(description="The page's place in the file, counting from 1.")
    width: int = Field(description="The page image's width in pixels, as first drawn.")
    height: int = Field(description="The page image's height in pixels, as first drawn.")
    sha256: str = Field(description="The SHA-256 digest, in hex, of the page image as first drawn.")
    turn: Literal[0, 90, 180, 270] = Field(
        description=(
            "How many degrees clockwise the sort said to turn the page to stand upright. The "
            "reads were shown it turned."
        )
    )
    blank: bool = Field(
        description="True when the sort found nothing on the page. Such a page is not read."
    )
    ink: Ink = Field(
        description=(
            "The share of the page's body that is much darker than its paper, from 0 to 1, to "
            "five decimal places. The body is the page as first drawn, less the top 4% and the "
            "bottom 4% of its height, where a fax machine prints its header line. The paper is "
            "the body's median grey level, and a pixel is ink when it is more than 64 levels "
            "darker. It checks the sort's word: a page with `blank` true and `ink` over 0.0005 "
            "gives the file the reason blank_page_has_marks."
        )
    )


class Step(_Result):
    """One request sent to a model."""

    id: int = Field(
        description=(
            "The step's number, from 1: the sort's requests in page order, then, document by "
            "document, its first read and its verifying reads in the order of the models. A "
            "request asked a second time follows the one it repeats."
        )
    )
    action: Action = Field(
        description="sort: what is on each page. read: a document's first read. verify: a "
        "verifying read of a document's critical fields."
    )
    model: str = Field(description="The name of the model asked.")
    document: int | None = Field(
        description="The document's place in `documents`, counting from 1; null for a sort."
    )
    pages: list[int] = Field(description="The pages shown, by their number in the file.")
    outcome: Outcome = Field(
        description=(
            "answered: the model gave an answer, usable or not. declined: it refused. "
            "cut_short: its answer stopped at the token cap. failed: the request raised an "
            "error and no answer came."
        )
    )
    decline_category: str | None = Field(
        description=(
            "The endpoint's category for a refusal: a short lower-case name, such as cyber or "
            "general_harms. Null when the outcome is not declined, when the endpoint gave no "
            "category, and when what it gave is not such a name. Only the category is kept of "
            "a refusal: its explanation is free text and is never recorded."
        )
    )
    input_tokens: int = Field(description="Input tokens the request took.")
    output_tokens: int = Field(description="Output tokens the request took.")
    started: Seconds = Field(
        description=(
            "When the request was sent, in seconds from the start of the read, to the "
            "millisecond. Requests of one read are sent side by side, so this and `seconds` "
            "put them in time order."
        )
    )
    seconds: Seconds = Field(
        description="How long the request took, in seconds, to the millisecond."
    )
    request_id: str | None = Field(
        description="The endpoint's own ID for the request, when it gave one."
    )


class FileResult(_Result):
    """Everything read from one file, with what read it and every step it took."""

    schema_version: Literal["2.1"] = Field(
        default=SCHEMA_VERSION, description="The version of this JSON's shape."
    )
    source: Source = Field(
        description="The file that was read: the caller's name for it, its digest, size and type."
    )
    setup: Setup = Field(description="What read the file.")
    started_at: datetime = Field(description="When the read started, in UTC.")
    seconds: Seconds = Field(description="How long the read took, in seconds, to the millisecond.")
    pages: list[PageInfo] = Field(description="Each page of the file, in order.")
    documents: list[Document] = Field(description="The documents found, in the order of the file.")
    disposition: Disposition = Field(
        description=(
            "What the whole file is, from the kinds of its documents. spam: the file holds at "
            "least one document and every one is junk. unknown: no document was found, or "
            "every document is other, or the file holds only junk and other with at least one "
            "other, or every document is junk but the file also has the reason "
            "page_fits_no_document or blank_page_has_marks, which says a page was placed in no "
            "document. mixed: at least one junk or other document sits beside a document of "
            "another kind. documents: every document is of a kind other than junk and other. "
            "The word comes from the sort alone: one model's word, checked by no second read, "
            "so a caller who throws spam away unseen trusts the sort that far."
        )
    )
    needs_review: list[Reason] = Field(
        default=[],
        description=(
            "Reasons a person should look at the file as a whole, such as a page that fits no "
            "document. Such a reason concerns every document in the file, since any of them may "
            "be missing a page. Each document lists its own. `needs_a_person(strict=...)` "
            "applies a caller's rule to the file and every document together."
        ),
    )
    steps: list[Step] = Field(
        description="Every request sent to a model, whatever came back, in order."
    )
    usage: Usage = Field(description="The totals of `steps`: requests and tokens.")

    def needs_a_person(self, *, strict: bool = True) -> bool:
        """Whether a person must look at this file before records are made from it.

        A reason on the file itself, such as a page that fits no document, concerns every
        document in the file, so it needs a person under either rule. Otherwise the file needs
        a person when any of its documents does, under the same rule
        (`Document.needs_a_person`).
        """
        if self.needs_review:
            return True
        return any(document.needs_a_person(strict=strict) for document in self.documents)

    def to_json(self, *, indent: int | None = 2) -> str:
        """The result as JSON text, every value written in full. `indent=None` gives one line."""
        return self.model_dump_json(indent=indent)

    # Printers that read __repr_args__, as rich and devtools do, see these too.
    def __repr_args__(self) -> list[tuple[str | None, Any]]:
        return [
            ("pages", len(self.pages)),
            ("documents", [document.kind for document in self.documents]),
            ("disposition", self.disposition),
            ("needs_review", len(self.needs_review)),
        ]

    def __repr__(self) -> str:
        args = ", ".join(f"{name}={value!r}" for name, value in self.__repr_args__())
        return f"FileResult({args})"

    __str__ = __repr__
