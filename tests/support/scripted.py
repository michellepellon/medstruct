# Stand-ins for tests: a VisionModel with scripted answers, and a Bedrock endpoint
# that replies to the real SDK client with scripted streams. Nothing leaves the machine.
import base64
import binascii
import json
import struct
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field

import httpx2
from anthropic import AnthropicBedrock, AnthropicBedrockMantle

from medstruct.models import ModelAnswer
from medstruct.pages import Page


@dataclass(frozen=True)
class Call:
    instructions: str
    page_numbers: list[int]
    schema: dict
    effort: str


Answer = ModelAnswer | dict | Exception


def request_of(call: Call) -> str:
    """Which request a call is, from the opening words of its instructions: "sort", "read" for
    a first read, or "verify" for a verifying read."""
    openings = {
        "You are sorting": "sort",
        "The pages above come from": "read",
        "Above is a file sent to": "verify",
    }
    for opening, request in openings.items():
        if call.instructions.startswith(opening):
            return request
    raise AssertionError("a call that is no request the reader makes")


def by_request(script: dict) -> Callable[[Call], Answer]:
    """Answers chosen by what is asked, for requests that run side by side in any order.

    A key of the script is "sort", "read" or "verify", for every request of that kind, or such
    a name with the first page shown, as ("read", 2), for one document or one sort window; that
    key wins. Its value is one answer, given every time, or a list of answers, given in turn
    (a request asked again follows the one it repeats, so a list scripts a retry).
    """
    lock = threading.Lock()
    script = {
        key: list(value) if isinstance(value, list) else value for key, value in script.items()
    }

    def answer(call: Call) -> Answer:
        request = request_of(call)
        for key in ((request, call.page_numbers[0]), request):
            if key in script:
                with lock:
                    value = script[key]
                    if not isinstance(value, list):
                        return value
                    if not value:
                        raise AssertionError(f"no answer left for {key}")
                    return value.pop(0)
        raise AssertionError(f"no answer scripted for {request} from page {call.page_numbers[0]}")

    return answer


class ScriptedModel:
    """Answers each ask with the next scripted answer, with what a function gives for the
    call, or, given a dict, by what is asked (`by_request`). The last two suit requests that
    come in no fixed order. Safe to call from several threads at once if a function given is
    too.

    A dict answer becomes an answer with 100 input and 10 output tokens; an exception is
    raised.
    """

    def __init__(
        self, answers: list[Answer] | dict | Callable[[Call], Answer], name: str = "scripted"
    ):
        if isinstance(answers, dict):
            answers = by_request(answers)
        self._answer_for = answers if callable(answers) else None
        self._answers = [] if callable(answers) else list(answers)
        self._name = name
        self._lock = threading.Lock()
        self.calls: list[Call] = []

    @property
    def name(self) -> str:
        return self._name

    def ask(
        self,
        *,
        instructions: str,
        pages: Sequence[Page],
        schema: dict,
        effort: str,
    ) -> ModelAnswer:
        call = Call(instructions, [page.number for page in pages], schema, effort)
        if self._answer_for is not None:
            with self._lock:
                self.calls.append(call)
            # Outside the lock, so calls can overlap while the function runs.
            answer = self._answer_for(call)
        else:
            with self._lock:
                self.calls.append(call)
                if not self._answers:
                    raise AssertionError(
                        f"ScriptedModel has no answer left for call {len(self.calls)}"
                    )
                answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, dict):
            return ModelAnswer(data=answer, declined=False, input_tokens=100, output_tokens=10)
        return answer


@dataclass(frozen=True)
class Streamed:
    """A 200 reply that streams one text answer.

    With `cut_after_start` the connection drops once the message has started. With
    `exception_after_start`, an exception frame of that type (such as "throttlingException")
    follows the start of the message, as Bedrock sends a failure mid-stream; an answer in SSE
    carries an error event of that type instead. `headers` go on the reply, such as a request ID.
    """

    text: str
    stop_reason: str = "end_turn"
    cut_after_start: bool = False
    exception_after_start: str = ""
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Status:
    """An error reply with this HTTP status and this message in its JSON body. `headers` go
    on the reply, such as a request ID."""

    status: int
    message: str
    headers: dict[str, str] = field(default_factory=dict)


def _header(name: str, value: str) -> bytes:
    encoded = value.encode()
    # Header value type 7 is a string.
    return (
        bytes([len(name)]) + name.encode() + bytes([7]) + struct.pack(">H", len(encoded)) + encoded
    )


def _frame(event: dict) -> bytes:
    """One AWS event stream message carrying a Messages API event, as Bedrock sends it."""
    headers = (
        _header(":event-type", "chunk")
        + _header(":content-type", "application/json")
        + _header(":message-type", "event")
    )
    payload = json.dumps({"bytes": base64.b64encode(json.dumps(event).encode()).decode()}).encode()
    return _message(headers, payload)


def _exception_frame(kind: str) -> bytes:
    """One AWS event stream message reporting a failure of this type."""
    headers = (
        _header(":exception-type", kind)
        + _header(":content-type", "application/json")
        + _header(":message-type", "exception")
    )
    return _message(headers, json.dumps({"message": "invented failure"}).encode())


def _sse(event: dict) -> bytes:
    """One server-sent event carrying a Messages API event, as the Messages API sends it."""
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


def _sse_error(kind: str) -> bytes:
    """One server-sent event reporting a failure of this type."""
    return _sse({"type": "error", "error": {"type": kind, "message": "invented failure"}})


def _message(headers: bytes, payload: bytes) -> bytes:
    total = 12 + len(headers) + len(payload) + 4
    prelude = struct.pack(">II", total, len(headers))
    prelude += struct.pack(">I", binascii.crc32(prelude))
    message = prelude + headers + payload
    return message + struct.pack(">I", binascii.crc32(message))


def _events(reply: Streamed) -> list[dict]:
    return [
        {
            "type": "message_start",
            "message": {
                "id": "msg_invented",
                "type": "message",
                "role": "assistant",
                "model": "invented",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 50, "output_tokens": 1},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": reply.text},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": reply.stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": 7},
        },
        {"type": "message_stop"},
    ]


class _Body(httpx2.SyncByteStream):
    def __init__(self, reply: Streamed, sse: bool):
        self._reply = reply
        self._sse = sse

    def __iter__(self) -> Iterator[bytes]:
        frame, exception_frame = (_sse, _sse_error) if self._sse else (_frame, _exception_frame)
        events = _events(self._reply)
        if self._reply.cut_after_start:
            yield frame(events[0])
            raise httpx2.RemoteProtocolError("peer closed connection")
        if self._reply.exception_after_start:
            yield frame(events[0])
            yield exception_frame(self._reply.exception_after_start)
            return
        for event in events:
            yield frame(event)


Reply = Streamed | Status | Exception


class ScriptedEndpoint:
    """Stands in for Bedrock's runtime endpoint: each request gets the next scripted reply, or
    what a function gives for the request's JSON body. Safe to call from several threads at once
    if the function given is too.

    A reply is a `Streamed` answer, a `Status` error, or an exception the connection raises.
    `requests` keeps every request the endpoint saw, with its JSON body.

    It stands in for the bedrock-mantle endpoint too: a request on the Messages API's path,
    which is where `mantle_client` sends, gets its answer in SSE, as that endpoint answers.
    """

    def __init__(self, replies: list[Reply] | Callable[[dict], Reply]):
        self._reply_for = replies if callable(replies) else None
        self._replies = [] if callable(replies) else list(replies)
        self._lock = threading.Lock()
        self.requests: list[dict] = []

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.read())
        if self._reply_for is not None:
            with self._lock:
                self.requests.append(body)
            # Outside the lock, so requests can overlap while the function runs.
            reply = self._reply_for(body)
        else:
            with self._lock:
                self.requests.append(body)
                if not self._replies:
                    raise AssertionError(
                        f"ScriptedEndpoint has no reply left for request {len(self.requests)}"
                    )
                reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, Status):
            return httpx2.Response(
                reply.status, headers=reply.headers, json={"message": reply.message}
            )
        sse = request.url.path.endswith("/v1/messages")
        encoding = "text/event-stream" if sse else "application/vnd.amazon.eventstream"
        return httpx2.Response(
            200, headers={"content-type": encoding, **reply.headers}, stream=_Body(reply, sse)
        )

    def client(self) -> AnthropicBedrock:
        """A real SDK client that reaches this endpoint. It signs with invented AWS keys."""
        return AnthropicBedrock(
            aws_region="us-east-2",
            aws_access_key="AKIAINVENTEDINVENTED",
            aws_secret_key="invented-secret-key",
            max_retries=0,
            open_telemetry=False,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self._handle)),
        )

    def mantle_client(self) -> AnthropicBedrockMantle:
        """A real SDK client of the bedrock-mantle route that reaches this endpoint. It signs
        with the same invented AWS keys."""
        return AnthropicBedrockMantle(
            aws_region="us-east-2",
            aws_access_key="AKIAINVENTEDINVENTED",
            aws_secret_key="invented-secret-key",
            max_retries=0,
            open_telemetry=False,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self._handle)),
        )
