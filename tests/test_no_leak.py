# The standing test of the library's central rule: nothing from a page or an extracted
# value reaches a log record, an exception or a printed result, even with logging at DEBUG.
import base64
import binascii
import io
import json
import logging
import re
import struct
import zlib

import pytest
from PIL import Image, TiffImagePlugin
from support.pdfs import make_form_pdf, make_pdf
from support.readings import complete
from support.scripted import ScriptedEndpoint, ScriptedModel, Status, Streamed

from medstruct import GENERAL, Extracted, FieldSpec, FileResult, Kind, Reader, Specialty
from medstruct.errors import LoggerAtDebug, MedstructError, ModelError, UnreadableFile
from medstruct.kinds.base import Text
from medstruct.models import ClaudeOnBedrock
from medstruct.pages import load_file

# Invented markers. Each stands for something a real file would hold.
TITLE = "ZQXTITLEMARKER"
VALUE = "ZQXVALUEMARKER"
# What a verifying read finds where the first read found VALUE.
OTHER = "ZQXOTHERMARKER"
# The caller's name for the file, which can hold a patient's name.
SOURCE = "ZQXSOURCEMARKER"
PDF = make_pdf([(425, 550)], text="INVENTED SAMPLE - ZQXPAGEMARKER")
SORTED = {
    "pages": [
        {
            "page": 1,
            "turn": 0,
            "blank": False,
            "parts": [
                {"kind": "authorization", "starts_document": True, "title": TITLE, "summary": ""}
            ],
        }
    ]
}
# A value in a list item, where the first read and a verifying read agree.
ITEM = "ZQXITEMMARKER"


def entry(path: str, item: int, value: str) -> dict:
    return {
        "path": path,
        "item": item,
        "value": value,
        "page": 1,
        "handwritten": False,
        "sure": True,
        "status": "read",
    }


# A whole reading: every critical field these leave out is reported blank.
READ = complete(
    GENERAL.kind("authorization"),
    {
        "fields": [entry("member.id", 0, VALUE), entry("identifiers.value", 1, ITEM)],
        "groups": [{"path": "identifiers", "count": 1}],
    },
)


@pytest.fixture
def records(caplog, monkeypatch):
    """Every log record any logger handles, set up as the adapter's refusal message advises.

    The root logger is at DEBUG and the 'anthropic' and 'botocore' loggers at INFO, so the
    adapter's guard lets requests through; the guard itself is tested in test_bedrock_request.py.
    Pillow's loggers are left at DEBUG with the root: a PDF is read whatever they are set to,
    and a test of an image file sets them itself.
    """
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.INFO, logger="anthropic")
    caplog.set_level(logging.INFO, logger="botocore")
    handled: list[logging.LogRecord] = []
    handle = logging.Logger.handle

    def capture(logger, record):
        handled.append(record)
        handle(logger, record)

    monkeypatch.setattr(logging.Logger, "handle", capture)
    return handled


def secrets() -> list[str]:
    """The markers, and a stretch of the page image's base64 as a request would carry it."""
    image = base64.b64encode(load_file(PDF).pages[0].png).decode()
    return [TITLE, VALUE, ITEM, OTHER, SOURCE, "ZQXPAGEMARKER", image[200:260]]


# A run of base64, long enough to hide a marker. Bedrock's frames carry each event this way.
BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")


def decoded(text: str, depth: int = 2) -> str:
    """The text, followed by what every base64 run in it decodes to, to `depth` levels."""
    found = [text]
    for run in BASE64_RUN.findall(text):
        try:
            inner = base64.b64decode(run + "=" * (-len(run) % 4)).decode("utf-8", "replace")
        except (binascii.Error, ValueError):
            continue
        found.append(decoded(inner, depth - 1) if depth > 1 else inner)
    return "\n".join(found)


def logged(records: list[logging.LogRecord]) -> str:
    """Every record as a handler would write it, with its base64 decoded beside it."""
    formatter = logging.Formatter()
    return decoded("\n".join(formatter.format(record) for record in records))


def chain(error: BaseException | None) -> list[BaseException]:
    """The error with every cause and context behind it."""
    seen: list[BaseException] = []
    while error is not None and error not in seen:
        seen.append(error)
        error = error.__cause__ or error.__context__
    return seen


def test_one_adapter_call_leaves_nothing_in_the_log_or_the_answer(records):
    reply = Streamed(json.dumps(READ), headers={"x-amzn-RequestId": "invented-request-id"})
    endpoint = ScriptedEndpoint([reply])
    model = ClaudeOnBedrock(client=endpoint.client())
    answer = model.ask(
        instructions=f'Read the document titled "{TITLE}".',
        pages=load_file(PDF).pages,
        schema={"type": "object"},
        effort="high",
    )
    assert answer.data == READ and answer.request_id == "invented-request-id"
    assert records, "the capture saw no record, so it proves nothing"
    # The model's name and the request ID are what a result records beside the answer.
    printed = logged(records) + repr(answer) + str(answer) + model.name + answer.request_id
    for secret in secrets():
        assert secret not in printed


def instructions_of(body: dict) -> str:
    """The instructions a request carries: its system message, after the pages."""
    return body["messages"][1]["content"]


def replying(read_reply):
    """A reply function: the sort answer to the sort, `read_reply` to every read."""

    def reply(body: dict):
        if instructions_of(body).startswith("You are sorting"):
            return Streamed(json.dumps(SORTED))
        return read_reply

    return reply


def test_a_whole_read_leaves_nothing_in_the_log_or_the_result(records):
    other = json.dumps(READ).replace(VALUE, OTHER)

    def reply(body: dict):
        said = instructions_of(body)
        # Each reply carries a request ID, as Bedrock's do.
        headers = {"x-amzn-RequestId": f"invented-{len(said)}"}
        if said.startswith("You are sorting"):
            return Streamed(json.dumps(SORTED), headers=headers)
        if said.startswith("Above is a file"):
            return Streamed(other, headers=headers)
        return Streamed(json.dumps(READ), headers=headers)

    endpoint = ScriptedEndpoint(reply)
    result = Reader(ClaudeOnBedrock(client=endpoint.client())).read(PDF, source_id=SOURCE)
    # The requests did carry the page and the title, so their absence below means something.
    assert all(TITLE in instructions_of(body) for body in endpoint.requests[1:])
    document = result.documents[0]
    assert document.title == TITLE and document.data.member.id == VALUE
    assert document.fields["member.id"].other_reads[0].value == OTHER
    assert all(step.request_id for step in result.steps)
    # What a result records beside the values: each step's model and request ID, the setup.
    recorded = " ".join(f"{step.model} {step.request_id}" for step in result.steps)
    recorded += result.setup.model_dump_json()
    # A result read back from its JSON, as a later tool reads one from a file.
    again = FileResult.model_validate_json(result.to_json())
    read_back = again.documents[0].data
    assert again.source.id == SOURCE and read_back["member"]["id"] == VALUE
    assert document.data.identifiers[0].value == read_back["identifiers"][0]["value"] == ITEM
    printed = (
        logged(records)
        + repr(result)
        + str(result)
        + repr(result.source)
        + repr(result.documents)
        + repr(document.data)
        + repr(document.data.member)
        + repr(document.data.identifiers)
        + repr(document.fields)
        + repr(result.steps)
        + recorded
        + repr(again)
        + repr(again.source)
        + repr(again.documents)
        + repr(read_back)
        + str(read_back)
        # A nested object, a list and a list item of the data read back.
        + repr(read_back["member"])
        + repr(read_back["identifiers"])
        + str(read_back["identifiers"][0])
    )
    for secret in secrets():
        assert secret not in printed


def test_a_failed_read_leaves_nothing_in_the_log_or_the_error(records):
    refused = Status(
        400, f"echoed back: {TITLE} {VALUE}", headers={"x-amzn-RequestId": "invented-failed-id"}
    )
    endpoint = ScriptedEndpoint(replying(refused))
    with pytest.raises(ModelError) as raised:
        Reader(ClaudeOnBedrock(client=endpoint.client())).read(PDF)
    errors = chain(raised.value)
    assert errors == [raised.value] and raised.value.request_id == "invented-failed-id"
    # The sort answered and a read failed; the error hands out the steps of both.
    assert [step.outcome for step in raised.value.steps][:2] == ["answered", "failed"]
    # Everything the error holds: its message, its status, the endpoint's request ID and the
    # steps of the requests the read had sent.
    printed = logged(records) + "".join(f"{e!r}{e}{e.args!r}{vars(e)!r}" for e in errors)
    for secret in secrets():
        assert secret not in printed


# What a refusal holds besides its category: the endpoint's explanation, which is free text,
# and whatever the model had written of an answer when it was stopped.
EXPLANATION = "ZQXEXPLANATIONMARKER"
PART_OF_AN_ANSWER = "ZQXDECLINEDMARKER"
REFUSED = Streamed(
    f'{{"fields": [{{"value": "{PART_OF_AN_ANSWER}',
    stop_reason="refusal",
    stop_details={
        "type": "refusal",
        "category": "general_harms",
        "explanation": f"{EXPLANATION}: the page names {VALUE}",
    },
)


def refusing(request: str):
    """A reply function that refuses the sort, the first read or the verifying read, as
    `request` says ("sort", "read" or "verify"), and answers the others."""

    def reply(body: dict):
        said = instructions_of(body)
        if said.startswith("You are sorting"):
            asked, answer = "sort", SORTED
        elif said.startswith("Above is a file"):
            asked, answer = "verify", READ
        else:
            asked, answer = "read", READ
        return REFUSED if asked == request else Streamed(json.dumps(answer))

    return reply


def test_a_declined_sort_leaves_only_the_category_of_its_refusal_on_the_error(records):
    endpoint = ScriptedEndpoint(refusing("sort"))
    with pytest.raises(ModelError) as raised:
        Reader(ClaudeOnBedrock(client=endpoint.client())).read(PDF)
    errors = chain(raised.value)
    assert errors == [raised.value] and str(raised.value) == "the model declined to sort the pages"
    # A declined sort leaves no result, so the step the error hands out is all that says why.
    assert [(s.action, s.outcome, s.decline_category) for s in raised.value.steps] == [
        ("sort", "declined", "general_harms")
    ]
    assert records, "the capture saw no record, so it proves nothing"
    printed = logged(records) + "".join(f"{e!r}{e}{e.args!r}{vars(e)!r}" for e in errors)
    for secret in (EXPLANATION, PART_OF_AN_ANSWER):
        assert secret not in printed


@pytest.mark.parametrize(
    ("declined", "reason"),
    [("read", "declined"), ("verify", "verify_failed")],
    ids=["first read", "verifying read"],
)
def test_a_declined_read_leaves_only_the_category_of_its_refusal_in_the_result(
    records, declined, reason
):
    endpoint = ScriptedEndpoint(refusing(declined))
    result = Reader(ClaudeOnBedrock(client=endpoint.client())).read(PDF)
    assert [why.code for why in result.documents[0].needs_review] == [reason]
    assert [(s.outcome, s.decline_category) for s in result.steps if s.action == declined] == [
        ("declined", "general_harms")
    ]
    again = FileResult.model_validate_json(result.to_json())
    assert records, "the capture saw no record, so it proves nothing"
    # The JSON holds every value read in full, so only what the refusal held is looked for.
    printed = (
        logged(records)
        + result.to_json()
        + repr(result)
        + repr(result.documents)
        + repr(result.steps)
        + repr(again)
        + repr(again.steps)
    )
    for secret in (EXPLANATION, PART_OF_AN_ANSWER):
        assert secret not in printed


class _Words(Extracted):
    words: Text = None


class _FailsOnTheValue:
    """An adopter's rule that raises an error quoting what was read."""

    paths = ("words",)

    def reasons(self, kind, data, *, today, code_table):
        yield from ()
        raise ValueError(f"cannot use {data.words}")


def test_an_adopters_rule_that_raises_carries_no_value_out_of_a_read(records):
    note = Kind(
        "note",
        "an invented note.",
        _Words,
        {"words": FieldSpec("text", True, note="the words.")},
        {},
        reading="A note is an invented page of words.",
        rules=(_FailsOnTheValue(),),
    )
    clinic = Specialty("clinic", "an invented clinic", (note, GENERAL.kind("other")))
    sort = json.loads(json.dumps(SORTED).replace("authorization", "note"))
    read = {"fields": [entry("words", 0, VALUE)], "groups": []}
    model = ScriptedModel({"sort": sort, "read": read, "verify": read})
    with pytest.raises(MedstructError) as raised:
        Reader(model, specialty=clinic).read(PDF)
    errors = chain(raised.value)
    assert errors == [raised.value] and "_FailsOnTheValue" in str(raised.value)
    printed = logged(records) + "".join(f"{e!r}{e}{e.args!r}" for e in errors)
    for secret in secrets():
        assert secret not in printed


# What a scanner or a fax server writes into an image file's own tags: a sender line, a
# subject, a file name. Pillow writes such tags to its loggers at DEBUG.
TAG = "ZQXTAGMARKER"


def tagged_tiff() -> bytes:
    """A TIFF with a document name, a description and an artist."""
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags[269], tags[270], tags[315] = f"{TAG} name", f"{TAG} description", f"{TAG} artist"
    out = io.BytesIO()
    Image.new("L", (200, 100), 255).save(out, format="TIFF", tiffinfo=tags)
    return out.getvalue()


def tagged_jpeg() -> bytes:
    """A JPEG with an EXIF description."""
    exif = Image.Exif()
    exif[0x010E] = f"{TAG} description"
    out = io.BytesIO()
    Image.new("L", (200, 100), 255).save(out, format="JPEG", exif=exif.tobytes())
    return out.getvalue()


def png_with_a_named_profile() -> bytes:
    """A PNG whose colour profile chunk carries a name."""
    out = io.BytesIO()
    Image.new("L", (200, 100), 255).save(out, format="PNG")
    png = out.getvalue()
    body = b"iCCP" + TAG.encode() + b"\0\0" + zlib.compress(b"an invented profile")
    chunk = struct.pack(">I", len(body) - 4) + body + struct.pack(">I", zlib.crc32(body))
    # The chunk goes after the header chunk, which ends at byte 33.
    return png[:33] + chunk + png[33:]


@pytest.mark.parametrize(
    "image",
    [tagged_tiff(), tagged_jpeg(), png_with_a_named_profile()],
    ids=["tiff tags", "jpeg exif", "png profile name"],
)
def test_an_image_files_own_tags_reach_no_log_and_no_error(records, caplog, image):
    assert TAG.encode() in image
    # As the README advises: the root at DEBUG, Pillow's logger above it. The file loads.
    caplog.set_level(logging.INFO, logger="PIL")
    assert load_file(image).pages
    # With Pillow's logger at DEBUG the file is not opened at all.
    caplog.set_level(logging.DEBUG, logger="PIL")
    with pytest.raises(LoggerAtDebug) as raised:
        load_file(image)
    errors = chain(raised.value)
    assert errors == [raised.value]
    printed = logged(records) + "".join(f"{e!r}{e}{e.args!r}" for e in errors)
    assert TAG not in printed


def test_a_pdf_form_leaves_its_typed_in_value_out_of_the_log_and_the_error(records):
    # A value typed into a form field is drawn on the page and written nowhere else: not when
    # the form is drawn (pypdfium2 logs a warning for a form with an XFA entry), and not when
    # a dynamic XFA form is refused.
    assert load_file(make_form_pdf(VALUE, appearance=False, xfa=True)).pages
    with pytest.raises(UnreadableFile) as raised:
        load_file(make_form_pdf(VALUE, appearance=True, xfa=True, needs_rendering=True))
    errors = chain(raised.value)
    assert errors == [raised.value]
    assert records, "the capture saw no record, so it proves nothing"
    printed = logged(records) + "".join(f"{e!r}{e}{e.args!r}" for e in errors)
    assert VALUE not in printed
