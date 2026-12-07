# The reader callers use: it loads a file, sorts its pages into documents, reads and
# verifies each document that has a format, checks it, and says how far to trust it.
import hashlib
import json
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, NamedTuple, TypeVar

from medstruct.checks import run_checks
from medstruct.compare import compare_readings
from medstruct.errors import ModelError
from medstruct.fieldnames import spec_path
from medstruct.kinds import Kind, critical_paths, paths_for
from medstruct.kinds.unread import JUNK, OTHER
from medstruct.models import ModelAnswer, VisionModel
from medstruct.pages import (
    DOTS_PER_INCH,
    MAX_LONG_EDGE,
    MAX_PAGE_PIXELS,
    MAX_PAGES_PER_REQUEST,
    MAX_PNG_BYTES,
    MAX_REQUEST_PNG_BYTES,
    MAX_VISUAL_TOKENS,
    MOST_INK_ON_A_BLANK_PAGE,
    FileSource,
    Page,
    first_pages_for_one_request,
    load_file,
)
from medstruct.read import (
    EFFORT,
    first_instructions,
    read_document,
    verify_document,
    verifying_instructions,
)
from medstruct.reasons import (
    BLANK_PAGE_HAS_MARKS,
    CANNOT_BE_READ,
    NO_DOCUMENT,
    NO_FORMAT,
    PAGE_FITS_NO_DOCUMENT,
    PAGE_NOT_SHOWN,
    VERIFY_FAILED,
)
from medstruct.result import (
    SCHEMA_VERSION,
    Action,
    Disposition,
    Document,
    FieldConfidence,
    FieldInfo,
    FileResult,
    Models,
    OtherRead,
    Outcome,
    PageInfo,
    Reason,
    Setup,
    Source,
    Step,
    Usage,
)
from medstruct.sort import PageSort, Span, build_spans, sort_instructions, sort_pages, turn_upright
from medstruct.specialty import GENERAL, Specialty
from medstruct.version import VERSION
from medstruct.wire import Noted, Reading, read_schema, sort_schema, to_document_data


class Reader:
    """Reads files with vision models. Its own code writes nothing to a log.

    `specialty` gives who receives the files, which the instructions name, and the kinds the
    pages are sorted into. A document of a kind with a model is read by `model`, and then each
    of `verifiers` reads its critical fields again, on its own, asked another way.

    The reads must all agree. A critical field is confirmed only when every verifier that
    answered read the value the first read did; any read that differs is a reason to look,
    and a verifier that fails is one too, while the others still count. Every read, the first
    one too, must report each critical field it is asked for, blank or not, so a field a read
    says nothing of is a reason as well: silence confirms nothing. Different models are less
    likely to make the same mistake than one model asked twice. `verifiers` of None means one
    verifying read by `model` itself; an empty sequence means none, and then nothing is
    confirmed.

    `sort_model` sorts the pages into documents; it defaults to `model`. A cheaper model for
    one step lets an adopter weigh its cost against the score. With `read_ssn` off, no request
    asks for a Social Security number. A file of more than `max_pages` pages is refused.

    One read sends its requests through one pool, `max_parallel` at a time: the sort's windows
    first, then every first read and verifying read of every document together. A verifying
    read starts without waiting for the first read, so a document whose first read fails has
    paid for verifying reads it cannot use; in return the wait is shorter, by an amount not
    measured. The result never depends on the order answers arrive. `read` keeps nothing on
    the reader, so one reader serves many threads at once.

    `setup` says what reads the files: each model's name, the settings, and a digest of what
    the reader builds every request from and each model's name, worked out once, here
    (`Setup.digest` lists what it holds). A reader's settings do not change once it is built,
    so every result it gives carries one true setup; for other settings, build another
    reader. A model's own settings, such as an adapter's token cap, are the model's, and the
    setup does not hold them.
    """

    __slots__ = (
        "_max_pages",
        "_max_parallel",
        "_model",
        "_read_ssn",
        "_setup",
        "_sort_model",
        "_specialty",
        "_verifiers",
    )

    def __init__(
        self,
        model: VisionModel,
        *,
        sort_model: VisionModel | None = None,
        verifiers: Sequence[VisionModel] | None = None,
        specialty: Specialty = GENERAL,
        read_ssn: bool = True,
        max_pages: int = 100,
        max_parallel: int = 4,
    ):
        if max_parallel < 1:
            raise ValueError("max_parallel must be at least 1")
        self._model = model
        self._specialty = specialty
        self._sort_model = model if sort_model is None else sort_model
        self._verifiers = (model,) if verifiers is None else tuple(verifiers)
        self._read_ssn = read_ssn
        self._max_pages = max_pages
        self._max_parallel = max_parallel
        models = Models(
            sort=self._sort_model.name,
            read=model.name,
            verify=tuple(verifier.name for verifier in self._verifiers),
        )
        self._setup = Setup(
            library=VERSION,
            specialty=specialty.name,
            models=models,
            effort=EFFORT,
            read_ssn=read_ssn,
            digest=_digest(specialty, models, read_ssn),
        )

    # No setting can be changed. `setup` says what each is; these two are read as they are.

    @property
    def specialty(self) -> Specialty:
        return self._specialty

    @property
    def max_parallel(self) -> int:
        return self._max_parallel

    @property
    def setup(self) -> Setup:
        """What reads the files, as every result of this reader records it."""
        return self._setup

    def read(self, source: FileSource, *, source_id: str | None = None) -> FileResult:
        """Read one file and return everything found in it, with every reason to look.

        `source` is a path, the file's bytes (bytes, bytearray or memoryview), or a file
        open for reading in binary. `source_id` is the caller's own name for the file, copied
        into the result as given. A document the model declines to read, answers for in a
        shape that does not fit, or cuts short at its token cap, is not an error: it comes
        back without data and with a reason.

        Raises:
            TypeError: `source_id` is not a string or None. It is checked before any page is
                read or any request is sent.
            UnreadableFile: the file cannot be read as a PDF or an image.
            TooManyPages: the file has more than `max_pages` pages.
            ModelError: a request to sort the pages or to read a document the first time
                failed, or the sort answer could not be used. Once one has failed, no request
                that has not started is sent. The error raised is that of the first sort
                window, or the first document, in file order whose request failed; when that
                request was never sent, the failure that stopped it. Its `steps` holds every
                request the read had sent, numbered as a result numbers them.
            LoggerAtDebug: a logger that writes patient data at DEBUG is enabled for DEBUG.
                For one of Pillow's, an image file is not opened. For one a model checks, as
                ClaudeOnBedrock checks `anthropic` and `botocore`, no request is sent.
            MedstructError: a kind's model refused the data read for a document, as a
                validator of an adopter's own may, or a rule of a kind raised an error.

        Any other error a model's `ask` raises, a verifier's included, passes through as it
        is: `ask` promises a ModelError for a failed request, so another is a bug or a setup
        error, not a reading to go without.
        """
        if source_id is not None and not isinstance(source_id, str):
            raise TypeError("source_id must be a string or None")
        started_at, clock = datetime.now(UTC), time.monotonic()
        today = date.today()
        loaded = load_file(source, max_pages=self._max_pages)
        reads: list[_DocumentRead] = []
        with ThreadPoolExecutor(max_workers=self._max_parallel) as threads:
            pool = _Halting(threads)
            sorter = _Recorder(self._sort_model, "sort", None, pool.halted, clock)
            try:
                sorted_pages = sort_pages(sorter, loaded.pages, self._specialty, pool)
                upright = {page.number: page for page in turn_upright(loaded.pages, sorted_pages)}
                spans, reasons = build_spans(sorted_pages)
                for number, span in enumerate(spans, start=1):
                    its_pages = [upright[n] for n in span.pages]
                    reads.append(self._start(pool, number, span, its_pages, clock))
                for one in reads:
                    one.collect()
            except BaseException as error:  # noqa: BLE001 - raised again below
                # No request is sent once one has failed: those not yet started are dropped,
                # and those under way end before the error leaves, so no thread runs on.
                threads.shutdown(wait=True, cancel_futures=True)
                failure = pool.failure if isinstance(error, _NotSent) else error
            else:
                failure = None
        steps = _numbered([sorter, *(recorder for one in reads for recorder in one.recorders)])
        # Raised here, outside the handler: a request that was not sent because another had
        # failed is not the error, the failure is, and it carries nothing behind it. A failed
        # request takes with it the steps of every request the read had sent.
        if failure is not None:
            if isinstance(failure, ModelError):
                failure.steps = steps
            raise failure
        documents = [self._document(one, today) for one in reads]
        pages = _page_infos(loaded.pages, sorted_pages)
        # A page the sort calls blank is shown to no read, on one model's word. The page's ink
        # checks that word without a model.
        reasons += [
            BLANK_PAGE_HAS_MARKS.about(page=page.number)
            for page in pages
            if page.blank and page.ink > MOST_INK_ON_A_BLANK_PAGE
        ]
        # A sort that wrongly calls every page blank would otherwise return nothing in silence.
        if not documents:
            reasons.append(NO_DOCUMENT.about())
        return FileResult(
            source=Source(
                id=source_id,
                sha256=loaded.sha256,
                size=loaded.size,
                media_type=loaded.media_type,
                pages=len(loaded.pages),
            ),
            setup=self._setup,
            started_at=started_at,
            seconds=time.monotonic() - clock,
            pages=pages,
            documents=documents,
            disposition=disposition_of(
                [document.kind for document in documents], [reason.code for reason in reasons]
            ),
            needs_review=_once(reasons),
            steps=steps,
            usage=Usage.of(steps),
        )

    def _start(
        self, pool: "_Halting", number: int, span: Span, pages: list[Page], clock: float
    ) -> "_DocumentRead":
        """Send the requests that read one document, all at once: the first read and each
        verifying read of its critical fields. Only a kind with a model is read. `clock` is
        when the read of the file began."""
        of_kind = self._specialty.kind(span.kind)
        one = _DocumentRead(span, of_kind)
        if of_kind.model is None:
            return one
        one.paths = paths_for(of_kind, read_ssn=self._read_ssn)
        one.critical = [path for path in critical_paths(of_kind) if path in one.paths]
        one.shown = [page.number for page in first_pages_for_one_request(pages)]
        one.first = _Recorder(self._model, "read", number, pool.halted, clock)
        one.reading_due = pool.submit(
            read_document,
            one.first,
            of_kind,
            pages,
            paths=one.paths,
            setting=self._specialty.setting,
            title=span.title,
        )
        # A kind with no critical field has nothing to verify, so no verifying read is sent.
        for verifier in self._verifiers if one.critical else ():
            recorder = _Recorder(verifier, "verify", number, pool.halted, clock)
            one.verifiers.append(recorder)
            one.verified_due.append(
                pool.submit(self._verify, recorder, of_kind, span, pages, one.critical)
            )
        return one

    def _verify(
        self, recorder: "_Recorder", of_kind: Kind, span: Span, pages: list[Page], paths: list[str]
    ) -> Reading | None:
        """One verifying read of the critical fields, or None when it failed in any way: an
        error, a refusal, or an answer cut short or unusable. Its step says which."""
        try:
            return verify_document(
                recorder,
                of_kind,
                pages,
                paths=paths,
                setting=self._specialty.setting,
                title=span.title,
            )
        except ModelError:
            return None

    def _document(self, one: "_DocumentRead", today: date) -> Document:
        """One document from what its requests gave, with every reason to look at it."""
        span, of_kind = one.span, one.kind
        found = Document(
            kind=span.kind,
            pages=span.pages,
            title=span.title,
            summary=span.summary,
            steps=[step for recorder in one.recorders for step in recorder.ids],
            confidence="unread",
        )
        if of_kind.model is None:
            if span.kind == OTHER.name:
                found.needs_review = [NO_FORMAT.about()]
            return found
        if one.reading is None:
            found.needs_review = _once(one.reasons)
            return found

        found.data, noted, converted = to_document_data(
            of_kind, one.reading, today=today, paths=one.paths
        )
        reasons = one.reasons + converted
        answered = [
            (recorder, reading)
            for recorder, reading in zip(one.verifiers, one.verified, strict=True)
            if reading is not None
        ]
        if len(answered) < len(one.verifiers):
            reasons.append(VERIFY_FAILED.about())
        comparison = compare_readings(
            of_kind, one.reading, [reading for _, reading in answered], paths=one.critical
        )
        reasons += comparison.reasons
        reasons += run_checks(
            of_kind, found.data, today=today, code_table=self._specialty.code_table
        )
        # A verifying read's step is its last request: the try whose answer was a reading.
        found.verified_by = [recorder.ids[-1] for recorder, _ in answered]
        # A field only a verifying read named is noted on the page that read gave.
        noted |= {name: Noted(page) for name, page in comparison.pages.items() if name not in noted}
        # A field is illegible when a read found it there and could not make it out, and no
        # read gave it a value: a read that differs from a read without a value has one.
        illegible = {name for name, field in noted.items() if field.illegible}
        illegible = (illegible | comparison.illegible) - comparison.others.keys()
        # A field no read could make out is never passed over in silence, critical or not.
        reasons += [
            CANNOT_BE_READ.about(name, critical=_is_critical(of_kind, name))
            for name in noted
            if name in illegible
        ]
        # The page of a field is the model's word. A page no read was shown cannot hold it;
        # the number stays as the model gave it.
        reasons += [
            PAGE_NOT_SHOWN.about(name, critical=_is_critical(of_kind, name))
            for name, field in noted.items()
            if field.page not in one.shown
        ]
        found.needs_review = _once(reasons)
        found.fields = {
            name: FieldInfo(
                page=field.page,
                handwritten=field.handwritten,
                confidence=_settled(of_kind, name, illegible, found, one.critical),
                printed=field.printed,
                other_reads=[
                    OtherRead(
                        step=found.verified_by[other.verifier],
                        status=other.status,
                        value=other.value,
                    )
                    for other in comparison.others.get(name, [])
                ],
            )
            for name, field in noted.items()
        }
        if found.needs_review:
            found.confidence = "doubtful"
        else:
            found.confidence = "confirmed" if found.verified_by else "single"
        return found


@dataclass
class _DocumentRead:
    """What the requests that read one document gave."""

    span: Span
    kind: Kind
    paths: list[str] = field(default_factory=list)
    critical: list[str] = field(default_factory=list)
    # The pages the reads were shown: the first of the document's that one request holds.
    shown: list[int] = field(default_factory=list)
    first: "_Recorder | None" = None
    reading: Reading | None = None
    reasons: list[Reason] = field(default_factory=list)
    verifiers: list["_Recorder"] = field(default_factory=list)
    # Each verifier's reading, in the order of `verifiers`; None where it failed.
    verified: list[Reading | None] = field(default_factory=list)
    # The requests under way, until `collect` waits for them.
    reading_due: "Future[tuple[Reading | None, list[Reason]]] | None" = None
    verified_due: "list[Future[Reading | None]]" = field(default_factory=list)

    def collect(self) -> None:
        """Wait for this document's requests. Raises what the first read raised."""
        if self.reading_due is not None:
            self.reading, self.reasons = self.reading_due.result()
        self.verified = [due.result() for due in self.verified_due]

    @property
    def recorders(self) -> list["_Recorder"]:
        """The recorders of this document's requests, in the order their steps are numbered."""
        return ([self.first] if self.first else []) + self.verifiers


class _NotSent(Exception):
    """A request not sent because another request of the same read had already failed."""


_T = TypeVar("_T")


class _Halting(Executor):
    """A read's pool that stops it sending requests once a task has failed.

    A task fails only when the read cannot go on: a sort window, or a document's first read.
    A verifying read's failure is caught inside its task. `halted` is set at the first
    failure, which `failure` keeps, and each recorder checks it before it sends.
    """

    def __init__(self, threads: Executor):
        self._threads = threads
        self._lock = threading.Lock()
        self.halted = threading.Event()
        self.failure: BaseException | None = None

    def submit(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> "Future[_T]":
        def task() -> _T:
            try:
                return fn(*args, **kwargs)
            except BaseException as error:
                with self._lock:
                    if self.failure is None and not isinstance(error, _NotSent):
                        self.failure = error
                self.halted.set()
                raise

        return self._threads.submit(task)


class _Sent(NamedTuple):
    """One request a recorder sent: what its step holds besides the step's number and what
    its recorder knows of every request it sends (the action, the model, the document)."""

    pages: list[int]
    outcome: Outcome
    decline_category: str | None
    input_tokens: int
    output_tokens: int
    started: float
    seconds: float
    request_id: str | None


class _Recorder:
    """Stands in for a model in one part of a read, and records every request it sends,
    whatever comes back. `started` is when the read began, on the monotonic clock. `ids`
    holds the numbers of its steps once they are given."""

    def __init__(
        self,
        model: VisionModel,
        action: Action,
        document: int | None,
        halted: threading.Event,
        started: float,
    ):
        self._model = model
        self._halted = halted
        self._read_started = started
        self._lock = threading.Lock()
        self._sent: list[_Sent] = []
        self.action = action
        self.document = document
        self.ids: list[int] = []

    @property
    def name(self) -> str:
        return self._model.name

    def ask(
        self, *, instructions: str, pages: Sequence[Page], schema: dict[str, Any], effort: str
    ) -> ModelAnswer:
        if self._halted.is_set():
            raise _NotSent
        sent = time.monotonic()
        # What is recorded when the request raises: it failed, and reports no tokens.
        outcome: Outcome = "failed"
        decline_category = None
        input_tokens = output_tokens = 0
        request_id = None
        try:
            answer = self._model.ask(
                instructions=instructions, pages=pages, schema=schema, effort=effort
            )
            if answer.declined:
                outcome = "declined"
                decline_category = answer.decline_category
            elif answer.cut_short:
                outcome = "cut_short"
            else:
                outcome = "answered"
            input_tokens, output_tokens = answer.input_tokens, answer.output_tokens
            request_id = answer.request_id
            return answer
        except ModelError as error:
            # A failed request still has the endpoint's ID, when the model's error gives it.
            request_id = error.request_id
            raise
        finally:
            request = _Sent(
                pages=[page.number for page in pages],
                outcome=outcome,
                decline_category=decline_category,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                started=sent - self._read_started,
                seconds=time.monotonic() - sent,
                request_id=request_id,
            )
            with self._lock:
                self._sent.append(request)

    def sent(self) -> list[_Sent]:
        """The requests in their fixed order: by the first page shown, so a sort's windows go
        in page order, and otherwise in the order sent, so a request asked again follows the
        one it repeats."""
        return sorted(self._sent, key=lambda request: request.pages[0])


def _numbered(recorders: Sequence[_Recorder]) -> list[Step]:
    """A step for every request the recorders sent, numbered from 1 in the order given; each
    recorder learns its steps' numbers."""
    numbered: list[Step] = []
    for recorder in recorders:
        for request in recorder.sent():
            recorder.ids.append(len(numbered) + 1)
            numbered.append(
                Step(
                    id=recorder.ids[-1],
                    action=recorder.action,
                    model=recorder.name,
                    document=recorder.document,
                    **request._asdict(),
                )
            )
    return numbered


def _page_infos(pages: Sequence[Page], sorted_pages: Sequence[PageSort]) -> list[PageInfo]:
    return [
        PageInfo(
            number=page.number,
            width=page.width,
            height=page.height,
            sha256=page.sha256,
            turn=entry.turn,
            blank=entry.blank and not entry.parts,
            ink=page.ink,
        )
        for page, entry in zip(pages, sorted_pages, strict=True)
    ]


# File reasons that say a page was placed in no document, read or junk.
_UNPLACED_PAGE = {PAGE_FITS_NO_DOCUMENT.code, BLANK_PAGE_HAS_MARKS.code}


def disposition_of(kinds: Sequence[str], file_reasons: Sequence[str]) -> Disposition:
    """What a whole file is, from the kinds of the documents found in it and the codes of the
    reasons on the file (FileResult.disposition). A specialty with no kind named junk never
    gives spam, and neither does a file with a page that no document holds."""
    found, unread = set(kinds), {JUNK.name, OTHER.name}
    if found and found <= {JUNK.name} and not _UNPLACED_PAGE & set(file_reasons):
        return "spam"
    if found <= unread:
        return "unknown"
    if found & unread:
        return "mixed"
    return "documents"


def _settled(
    of_kind: Kind, name: str, illegible: set[str], document: Document, critical: list[str]
) -> FieldConfidence:
    """How far one field of a document can be trusted, decided here and nowhere else, once
    the document has all its reasons and knows which verifying reads counted.

    A field on the page that no read could make out is illegible. Otherwise a field a reason
    names, or whose list a reason names, is doubtful; a critical field is confirmed when a
    verifying read counted, since every difference between the reads is a reason; and any
    other field is single.
    """
    named = {reason.field for reason in document.needs_review}
    group = name.split(".")[0]
    if name in illegible:
        return "illegible"
    if name in named or (group in of_kind.groups and group in named):
        return "doubtful"
    if document.verified_by and spec_path(name) in critical:
        return "confirmed"
    return "single"


def _digest(specialty: Specialty, models: Models, read_ssn: bool) -> str:
    """The SHA-256 of a canonical JSON of what a reader builds its requests from: each read
    kind's instructions and schemas, the library and schema versions, the specialty, the
    models' names, the effort, `read_ssn`, the page limits and the billing-code table. A
    request's `max_tokens` is left out on purpose: it belongs to the model's adapter, not to
    the reader, and `Setup` says so."""
    kinds = {}
    for of_kind in specialty.kinds:
        if of_kind.model is None:
            continue
        paths = paths_for(of_kind, read_ssn=read_ssn)
        critical = [path for path in critical_paths(of_kind) if path in paths]
        kinds[of_kind.name] = {
            "first_read": first_instructions(of_kind, paths, None, specialty.setting),
            "verifying_read": verifying_instructions(of_kind, critical, None, specialty.setting),
            "read_schema": read_schema(of_kind, paths=paths),
            "verifying_schema": read_schema(of_kind, paths=critical),
        }
    table = specialty.code_table
    built = {
        "library": VERSION,
        "schema_version": SCHEMA_VERSION,
        "specialty": specialty.name,
        "models": models.model_dump(),
        "effort": EFFORT,
        "read_ssn": read_ssn,
        "page_limits": {
            "dots_per_inch": DOTS_PER_INCH,
            "max_long_edge": MAX_LONG_EDGE,
            "max_visual_tokens": MAX_VISUAL_TOKENS,
            "max_png_bytes": MAX_PNG_BYTES,
            "max_page_pixels": MAX_PAGE_PIXELS,
            "max_pages_per_request": MAX_PAGES_PER_REQUEST,
            "max_request_png_bytes": MAX_REQUEST_PNG_BYTES,
        },
        "code_table": None
        if table is None
        else [
            [code, *(None if day is None else day.isoformat() for day in period)]
            for code, periods in sorted(table.periods.items())
            for period in periods
        ],
        "sort_instructions": sort_instructions(specialty),
        "sort_schema": sort_schema([k.name for k in specialty.kinds]),
        "kinds": kinds,
    }
    canonical = json.dumps(built, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _is_critical(of_kind: Kind, name: str) -> bool:
    return of_kind.fields[spec_path(name)].critical


def _once(reasons: list[Reason]) -> list[Reason]:
    """The reasons in order, each one only once."""
    kept: list[Reason] = []
    for reason in reasons:
        if reason not in kept:
            kept.append(reason)
    return kept
