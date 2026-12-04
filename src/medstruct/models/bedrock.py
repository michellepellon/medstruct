# Asks Claude on Amazon Bedrock to read page images and answer in a JSON schema.
# Requests and answers hold page content, so neither is logged or put in an error.
import base64
import json
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from anthropic import AnthropicBedrock, AnthropicBedrockMantle, APIStatusError, Timeout
from anthropic.types import ContentBlock, Message

from medstruct.debug_guard import refusal_at_debug
from medstruct.errors import LoggerAtDebug, MedstructError, ModelError
from medstruct.models.base import ModelAnswer
from medstruct.pages import MAX_PAGES_PER_REQUEST, MAX_REQUEST_PNG_BYTES, Page

# The three current Claude tiers, as Bedrock inference profile IDs routed within the United
# States. The Claude API reference's table of Bedrock IDs (shared/model-migration.md, "Amazon
# Bedrock model IDs") gives anthropic.claude-opus-5-5, anthropic.claude-sonnet-5-5 and
# anthropic.claude-haiku-5-5. That table is written for the bedrock-mantle endpoint; that the
# same IDs, behind the "us." profile, serve on bedrock-runtime is proven live for Opus only and
# inferred for the other two. This library has not called the Sonnet and Haiku IDs live.
OPUS = "us.anthropic.claude-opus-5-5"
SONNET = "us.anthropic.claude-sonnet-5-5"
HAIKU = "us.anthropic.claude-haiku-5-5"
DEFAULT_MODEL = OPUS
DEFAULT_MAX_TOKENS = 32000

# A model can think for minutes without sending a byte, so the read window is minutes, not
# seconds. Five minutes of silence still ends a stalled connection sooner than the SDK's ten.
# The SDK's own retries stay as they are.
_TIMEOUT = Timeout(300.0, connect=10.0)

# The loggers that write page content at DEBUG, each after its parent. "anthropic._base_client"
# logs every request, page images and instructions included; ANTHROPIC_LOG=debug sets its
# parent "anthropic" to DEBUG. "botocore.parsers" logs the body of every event-stream frame
# of the answer, which holds the answer's text as base64.
_LOGGERS_THAT_WRITE_CONTENT = (
    "anthropic",
    "anthropic._base_client",
    "botocore",
    "botocore.parsers",
)
TRACED_CLIENT = (
    "the client passed in has OpenTelemetry tracing on, where spans could carry the model's "
    "answer; build it with open_telemetry=False"
)


def build_request(
    *,
    instructions: str,
    pages: Sequence[Page],
    schema: dict[str, Any],
    effort: str,
    model: str,
    max_tokens: int,
) -> dict[str, Any]:
    """Return the keyword arguments for the Messages API.

    Each page goes inline as a base64 PNG after a label with its number in the file, in the
    user turn. The instructions come last, as a system message after it: a file is input from
    strangers, and text in the user turn cannot pose as a system message.

    Raises:
        ValueError: no pages, more pages than `MAX_PAGES_PER_REQUEST`, or page images of more
            than `MAX_REQUEST_PNG_BYTES` in all (both from `medstruct.pages`).
    """
    if not pages:
        raise ValueError("a request holds at least one page")
    if len(pages) > MAX_PAGES_PER_REQUEST:
        raise ValueError(f"a request holds at most {MAX_PAGES_PER_REQUEST} pages")
    if sum(len(page.png) for page in pages) > MAX_REQUEST_PNG_BYTES:
        raise ValueError(f"a request holds at most {MAX_REQUEST_PNG_BYTES} bytes of page images")
    content: list[dict[str, Any]] = []
    for page in pages:
        content.append({"type": "text", "text": f"Page {page.number}:"})
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.b64encode(page.png).decode(),
                },
            }
        )
    return {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "user", "content": content},
            {"role": "system", "content": instructions},
        ],
        "output_config": {
            "effort": effort,
            "format": {"type": "json_schema", "schema": schema},
        },
    }


def parse_response(response: Message, request_id: str | None = None) -> ModelAnswer:
    """Read a final message from the Messages API. Never raises on a bad answer.

    A refusal is reported as declined, and an answer stopped at `max_tokens` as cut short;
    the content of neither is read. Text that is not a JSON object, or no text at all, gives
    no data. The answer carries `request_id`, the endpoint's ID for the request.
    """
    input_tokens = response.usage.input_tokens
    output_tokens = response.usage.output_tokens
    if response.stop_reason == "refusal":
        return ModelAnswer(
            data=None,
            declined=True,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            request_id=request_id,
        )
    if response.stop_reason == "max_tokens":
        return ModelAnswer(
            data=None,
            declined=False,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cut_short=True,
            request_id=request_id,
        )
    return ModelAnswer(
        data=_json_object(response.content),
        declined=False,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        request_id=request_id,
    )


def _json_object(content: Sequence[ContentBlock]) -> dict[str, Any] | None:
    text = next((block.text for block in content if block.type == "text"), None)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # The error keeps the whole text, so it must not escape.
        return None
    return data if isinstance(data, dict) else None


def _request_id(headers: Mapping[str, str]) -> str | None:
    """The endpoint's ID for the request, from the response's headers, whose names ignore case.

    AWS services name it in `x-amzn-RequestId`. The SDK's own `request_id` reads only
    `request-id`, the Claude API's header, which is the fallback here.
    """
    return headers.get("x-amzn-requestid") or headers.get("request-id")


class ClaudeOnBedrock:
    """A VisionModel that asks Claude on Amazon Bedrock.

    `ask` is safe to call from several threads at once; their requests run side by side over
    the one client. Its HTTP client (httpx2.Client) is documented as safe to share between
    threads. Signing shares one cached boto3 Session and its live, refreshable credentials, whose
    first load and refresh can race: so the first request runs alone, and a 403 is tried again.
    That guard is per adapter, while the Session is cached for the whole process, so two
    adapters that both start cold at the same moment are not kept apart.

    It reaches Bedrock's runtime endpoint (bedrock-runtime) in the given region through the
    SDK's AnthropicBedrock client, built with tracing off. The model is an inference profile
    ID: the default `us.` profile keeps requests within the United States, and a caller
    elsewhere passes their own profile ID. Credentials come from boto3's default chain, which
    honours AWS_PROFILE; if AWS_BEARER_TOKEN_BEDROCK is set, the SDK sends that token instead
    and signs nothing.

    Bedrock has a second endpoint for Claude, bedrock-mantle. The adapter stays on
    bedrock-runtime by default: it is the only route this library has been run against, its
    `us.` profile is how requests are kept within the United States, and a move needs proof
    against the real endpoint first. To use the other route, pass the SDK's client for it,
    `client=AnthropicBedrockMantle(aws_region=..., open_telemetry=False)`, with a `model` ID of
    that endpoint, which has no region prefix (`anthropic.claude-opus-5-5`). The adapter works
    over it unchanged, which only a scripted endpoint has proven so far, and where requests
    are then processed is for the caller to check.

    Each request is streamed and only the final message is read, so an answer can run to
    `max_tokens` (32,000 by default). A connection silent for five minutes times out.

    Retries come from two places. The SDK retries sending a request and receiving the
    response headers (twice by default) after a connection error, a timeout, or a status of
    408, 409, 429 or 500 and above; it retries nothing once the answer has started. `ask` then
    tries the whole request once more after any failure but an error status the endpoint gave
    in place of an answer, which the SDK already retried as far as its status allows. A 403 is
    the exception: it is tried once more, since a request signed while the credentials refresh
    can be refused that way and the next one goes through. A failure once the answer has
    started is tried again: a connection dropped or timed out mid-stream,
    whatever class the HTTP layer raises for it, and a failure the endpoint reports mid-stream
    (such as throttling), which the SDK raises as an APIStatusError carrying the stream's own
    status of 200. A second failure of any kind raises ModelError, which names only the
    failure's class and, for an error status, that status; it carries the endpoint's ID for
    the request that failed last, when the endpoint gave one.
    """

    def __init__(
        self,
        *,
        region: str | None = None,
        model: str = DEFAULT_MODEL,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        client: AnthropicBedrock | AnthropicBedrockMantle | None = None,
    ):
        """Give a region, or a client of your own: one or the other.

        A client passed in is used as it is. It must be built with tracing off
        (`open_telemetry=False`), or its spans could carry the model's answer.

        Raises:
            ValueError: both a region and a client were given, or neither.
            MedstructError: the client passed in has tracing on.
        """
        self._model = model
        self.max_tokens = max_tokens
        self._first_lock = threading.Lock()
        self._first_sent = False
        if region is None and client is None:
            raise ValueError("give a region or a client")
        if region is not None and client is not None:
            raise ValueError("give a region or a client, not both")
        if client is not None:
            if client.open_telemetry["traces"]["enabled"]:
                raise MedstructError(TRACED_CLIENT)
            self._client = client
        else:
            # A client given no tracing option takes one from the environment, which can ask
            # for the content of requests and answers on its spans. False turns spans off.
            self._client = AnthropicBedrock(
                aws_region=region, timeout=_TIMEOUT, open_telemetry=False
            )

    @property
    def name(self) -> str:
        """The model ID each request sends."""
        return self._model

    def ask(
        self,
        *,
        instructions: str,
        pages: Sequence[Page],
        schema: dict[str, Any],
        effort: str,
    ) -> ModelAnswer:
        """Send one streamed request and return the model's answer. Safe to call from several
        threads at once.

        A failure gets one more try, unless it is an error status other than 403 the endpoint
        gave in place of an answer (see the class). The loggers are checked before each try.

        Raises:
            LoggerAtDebug: an 'anthropic' or 'botocore' logger is enabled for DEBUG; nothing
                was sent.
            ModelError: the request failed, after every retry.
            ValueError: no pages, or more than one request holds (see `build_request`).
        """
        request = build_request(
            instructions=instructions,
            pages=pages,
            schema=schema,
            effort=effort,
            model=self._model,
            max_tokens=self.max_tokens,
        )
        outcome = self._send_in_turn(request)
        # Error trackers record the local variables of a traceback's frames, so nothing that
        # holds page content is left here when an error is raised.
        del request, instructions, pages
        if isinstance(outcome, MedstructError):
            # Raised here, outside any except block, so no SDK error is its context.
            raise outcome
        return parse_response(*outcome)

    def _send_in_turn(self, request: dict[str, Any]) -> tuple[Message, str | None] | MedstructError:
        """Send the adapter's first request alone, then every later one with no lock taken.

        The SDK signs through one boto3 Session it caches (anthropic/lib/aws/_auth.py). Threads
        that miss that cache together each build their own Session and credentials, and with an
        expired `aws login` cache each would refresh the same token at once. Requests that come
        while the first is out wait for it to end, whatever its outcome. A request the DEBUG
        guard refuses sends nothing, so the next one is still the first.
        """
        if not self._first_sent:
            with self._first_lock:
                if not self._first_sent:
                    outcome = None
                    try:
                        outcome = self._send(request)
                        return outcome
                    finally:
                        self._first_sent = not isinstance(outcome, LoggerAtDebug)
        return self._send(request)

    def _send(self, request: dict[str, Any]) -> tuple[Message, str | None] | MedstructError:
        """Try the request at most twice. Return the final message with the endpoint's ID for
        the request, or the error for `ask` to raise. It returns every error rather than
        raising it, so this frame, which holds the request, is in the traceback of no error the
        library raises."""
        failure = ""
        status: int | None = None
        request_id: str | None = None
        for _ in range(2):
            refusal = refusal_at_debug(
                _LOGGERS_THAT_WRITE_CONTENT,
                would_log="the request and the answer, with their page content,",
                undone="no request was sent",
                also=", and unset ANTHROPIC_LOG",
            )
            if refusal is not None:
                return refusal
            try:
                with self._client.messages.stream(**request) as stream:
                    return stream.get_final_message(), _request_id(stream.response.headers)
            # The SDK's error can quote the request, so only its class and status are kept,
            # and the endpoint's ID for the request: a status error keeps the response it came
            # with (`response`), whose headers name the request as an answer's do.
            except APIStatusError as error:
                failure, status = type(error).__name__, None
                request_id = _request_id(error.response.headers)
                # Below 400 is the stream's own status: the endpoint reported a failure after
                # the answer started, where the SDK retries nothing. It is tried again here.
                if error.status_code < 400:
                    continue
                status = error.status_code
                # The SDK signs with live credentials, not a frozen copy, so a request signed
                # while another thread refreshes them can pair a new key with an old secret, and
                # the endpoint answers 403. The SDK does not retry a 403; it is tried again here.
                if status == 403:
                    continue
                break
            except Exception as error:  # noqa: BLE001 - any failure, whatever its class
                failure, status, request_id = type(error).__name__, None, None
                continue
        message = f"the model request failed: {failure}"
        if status is not None:
            message += f" (status {status})"
        return ModelError(message, status=status, request_id=request_id)
