# Tests for the Bedrock adapter: the request it builds, how it reads an answer,
# and how it reports a failed request, using invented blank pages only.
import base64
import contextlib
import inspect
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from support.pdfs import make_pdf
from support.scripted import ScriptedEndpoint, ScriptedModel, Status, Streamed

from medstruct.errors import LoggerAtDebug, MedstructError, ModelError
from medstruct.models import ClaudeOnBedrock, ModelAnswer, VisionModel
from medstruct.models.bedrock import (
    DEFAULT_MODEL,
    build_request,
    parse_response,
)
from medstruct.pages import MAX_PAGES_PER_REQUEST, MAX_REQUEST_PNG_BYTES, Page, load_file


def test_each_page_is_labelled_and_sent_inline_as_png_and_the_instructions_come_as_system():
    one, two = load_file(make_pdf([(850, 1100)] * 2)).pages
    request = build_request(
        instructions="Sort these pages.",
        pages=[one, two],
        schema={"type": "object"},
        effort="high",
        model=DEFAULT_MODEL,
        max_tokens=16000,
    )
    # The pages come from strangers, so they travel in the user turn. The instructions travel
    # after them on the operator's channel, which text in the user turn cannot imitate.
    user, system = request["messages"]
    assert user["role"] == "user" and system == {"role": "system", "content": "Sort these pages."}
    content = user["content"]
    assert [block["type"] for block in content] == ["text", "image", "text", "image"]
    assert content[0]["text"] == "Page 1:" and content[2]["text"] == "Page 2:"
    assert content[1]["source"] == {
        "type": "base64",
        "media_type": "image/png",
        "data": base64.b64encode(one.png).decode(),
    }
    assert request["model"] == DEFAULT_MODEL and request["max_tokens"] == 16000
    assert request["output_config"] == {
        "effort": "high",
        "format": {"type": "json_schema", "schema": {"type": "object"}},
    }
    assert "tool_choice" not in request and "temperature" not in request


def test_the_default_model_is_reached_through_bedrock_runtime_in_the_region_given():
    model = ClaudeOnBedrock(region="us-east-2")
    assert model.name == DEFAULT_MODEL
    assert str(model._client.base_url).startswith("https://bedrock-runtime.us-east-2.amazonaws.com")


def test_a_vision_model_says_what_it_is_and_it_cannot_be_changed():
    assert isinstance(inspect.getattr_static(VisionModel, "name"), property)
    model = ClaudeOnBedrock(region="us-east-2")
    with pytest.raises(AttributeError):
        model.name = "another"


def test_the_adapters_name_is_the_model_id_it_sends():
    messages = _StreamedMessages(final=_final('{"fields": [], "groups": []}'))
    model = _model_with(messages, model="us.anthropic.invented-model")
    assert model.name == "us.anthropic.invented-model"
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    model.ask(instructions="Read.", pages=[page], schema={"type": "object"}, effort="high")
    assert messages.requests[0]["model"] == model.name


def test_the_scripted_model_takes_a_name_and_has_one_by_default():
    assert ScriptedModel([]).name == "scripted"
    assert ScriptedModel([], name="invented-model").name == "invented-model"


def test_page_labels_follow_the_file_not_the_request():
    pages = load_file(make_pdf([(850, 1100)] * 3)).pages
    request = build_request(
        instructions="Read.",
        pages=pages[1:],
        schema={"type": "object"},
        effort="high",
        model="m",
        max_tokens=1,
    )
    assert request["messages"][0]["content"][0]["text"] == "Page 2:"


def _request_of(pages):
    return build_request(
        instructions="x", pages=pages, schema={}, effort="high", model="m", max_tokens=1
    )


def test_a_request_holds_at_least_one_page():
    with pytest.raises(ValueError):
        _request_of([])


def test_one_request_holds_at_most_the_pages_the_library_allows():
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    _request_of([page] * MAX_PAGES_PER_REQUEST)
    with pytest.raises(ValueError):
        _request_of([page] * (MAX_PAGES_PER_REQUEST + 1))


def test_one_request_holds_at_most_the_image_bytes_the_library_allows():
    # Invented bytes stand in for images: only their size matters here.
    half = MAX_REQUEST_PNG_BYTES // 2

    def page(number: int, size: int) -> Page:
        return Page(number=number, png=bytes(size), width=1, height=1, ink=0)

    _request_of([page(1, half), page(2, MAX_REQUEST_PNG_BYTES - half)])
    with pytest.raises(ValueError):
        _request_of([page(1, half), page(2, half + 1)])


def test_a_declined_answer_is_reported_and_not_parsed():
    response = SimpleNamespace(
        stop_reason="refusal",
        content=[],
        usage=SimpleNamespace(input_tokens=50, output_tokens=0),
    )
    assert parse_response(response) == ModelAnswer(
        data=None, declined=True, input_tokens=50, output_tokens=0
    )


def test_an_answer_is_parsed_from_its_text_block():
    response = SimpleNamespace(
        stop_reason="end_turn",
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text='{"fields": [], "groups": []}'),
        ],
        usage=SimpleNamespace(input_tokens=50, output_tokens=7),
    )
    assert parse_response(response).data == {"fields": [], "groups": []}


@pytest.mark.parametrize(
    "content",
    [
        [SimpleNamespace(type="text", text='{"fields": [{"path": "INVENTED')],
        [SimpleNamespace(type="text", text="not json at all")],
        [SimpleNamespace(type="text", text='["a list", "not an object"]')],
        [SimpleNamespace(type="thinking", thinking="")],
    ],
    ids=["broken json", "not json", "a list", "no text block"],
)
def test_an_answer_that_is_not_a_json_object_gives_no_data(content):
    response = SimpleNamespace(
        stop_reason="end_turn",
        content=content,
        usage=SimpleNamespace(input_tokens=50, output_tokens=9),
    )
    assert parse_response(response) == ModelAnswer(
        data=None, declined=False, input_tokens=50, output_tokens=9
    )


def test_an_answer_stopped_at_the_token_cap_is_cut_short_and_not_parsed():
    response = SimpleNamespace(
        stop_reason="max_tokens",
        content=[SimpleNamespace(type="text", text='{"fields": [], "groups": []}')],
        usage=SimpleNamespace(input_tokens=50, output_tokens=32000),
    )
    assert parse_response(response) == ModelAnswer(
        data=None, declined=False, input_tokens=50, output_tokens=32000, cut_short=True
    )


class _StreamedMessages:
    """Stands in for client.messages: `stream` gives a context manager, as the SDK's helper does.

    `fail_at` names the step that raises the error: opening the stream, entering it, or
    reading the final message.
    """

    def __init__(self, *, final=None, error: Exception | None = None, fail_at: str = ""):
        self.final = final
        self.error = error
        self.fail_at = fail_at
        self.requests: list[dict] = []

    def create(self, **request):
        raise AssertionError("the adapter must stream, not call create")

    @contextlib.contextmanager
    def _opened(self):
        if self.fail_at == "enter":
            raise self.error
        yield SimpleNamespace(
            get_final_message=self._final_message, response=SimpleNamespace(headers={})
        )

    def _final_message(self):
        if self.fail_at == "final":
            raise self.error
        return self.final

    def stream(self, **request):
        self.requests.append(request)
        if self.fail_at == "open":
            raise self.error
        return self._opened()


def _model_with(messages: _StreamedMessages, model: str = DEFAULT_MODEL) -> ClaudeOnBedrock:
    adapter = ClaudeOnBedrock(region="us-east-2", model=model)
    adapter._client = SimpleNamespace(messages=messages)
    return adapter


def _final(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=50, output_tokens=7),
    )


def test_ask_streams_the_request_and_reads_the_final_message():
    messages = _StreamedMessages(final=_final('{"fields": [], "groups": []}'))
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    answer = _model_with(messages).ask(
        instructions="Read.", pages=[page], schema={"type": "object"}, effort="high"
    )
    assert answer == ModelAnswer(
        data={"fields": [], "groups": []}, declined=False, input_tokens=50, output_tokens=7
    )
    (request,) = messages.requests
    assert request == build_request(
        instructions="Read.",
        pages=[page],
        schema={"type": "object"},
        effort="high",
        model=DEFAULT_MODEL,
        max_tokens=32000,
    )


def test_the_default_max_tokens_is_32000():
    assert ClaudeOnBedrock(region="us-east-2").max_tokens == 32000


def test_a_silent_connection_ends_after_five_minutes_and_retries_stay_the_sdks():
    client = ClaudeOnBedrock(region="us-east-2")._client
    assert client.timeout == anthropic.Timeout(300.0, connect=10.0)
    assert (client.timeout.connect, client.timeout.read) == (10.0, 300.0)
    assert client.max_retries == anthropic.DEFAULT_MAX_RETRIES


def _status_error() -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://bedrock.invalid/v1/messages")
    response = httpx2.Response(400, request=request)
    return anthropic.BadRequestError("INVENTED PAGE TEXT echoed back", response=response, body=None)


def _connection_error() -> anthropic.APIConnectionError:
    request = httpx2.Request("POST", "https://bedrock.invalid/v1/messages")
    return anthropic.APIConnectionError(message="INVENTED PAGE TEXT", request=request)


@pytest.mark.parametrize("fail_at", ["open", "enter", "final"])
@pytest.mark.parametrize(
    ("error", "status"),
    [(_status_error(), 400), (_connection_error(), None)],
    ids=["status", "connection"],
)
def test_a_failed_request_names_only_the_error_class_and_status(error, status, fail_at):
    model = _model_with(_StreamedMessages(error=error, fail_at=fail_at))
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    with pytest.raises(ModelError) as raised:
        model.ask(instructions="Read.", pages=[page], schema={"type": "object"}, effort="high")
    assert raised.value.status == status
    assert type(error).__name__ in str(raised.value)
    assert "INVENTED" not in str(raised.value)
    # The SDK's error can hold the request, so it must not be reachable from ours.
    assert raised.value.__cause__ is None and raised.value.__context__ is None


def test_the_client_it_builds_has_no_traces_whatever_the_environment_says(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE", "content")
    client = ClaudeOnBedrock(region="us-east-2")._client
    assert client.open_telemetry["traces"]["enabled"] is False


def test_a_client_passed_in_is_the_one_used():
    endpoint = ScriptedEndpoint([Streamed('{"fields": [], "groups": []}')])
    client = endpoint.client()
    model = ClaudeOnBedrock(client=client)
    assert model._client is client
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    model.ask(instructions="Read.", pages=[page], schema={"type": "object"}, effort="high")
    assert len(endpoint.requests) == 1


def test_a_model_needs_a_region_or_a_client():
    with pytest.raises(ValueError, match="^give a region or a client$"):
        ClaudeOnBedrock()


def test_a_model_takes_a_region_or_a_client_not_both():
    with pytest.raises(ValueError, match="^give a region or a client, not both$"):
        ClaudeOnBedrock(region="us-east-2", client=ScriptedEndpoint([]).client())


def test_a_client_passed_in_with_tracing_on_is_refused():
    traced = anthropic.AnthropicBedrock(aws_region="us-east-2", api_key="invented")
    assert traced.open_telemetry["traces"]["enabled"]
    with pytest.raises(MedstructError) as raised:
        ClaudeOnBedrock(client=traced)
    assert "open_telemetry=False" in str(raised.value)


@pytest.mark.parametrize(
    ("at_debug", "named"),
    [
        ("anthropic", ["'anthropic'"]),
        ("anthropic._base_client", ["'anthropic._base_client'"]),
        ("botocore", ["'botocore'"]),
        ("botocore.parsers", ["'botocore.parsers'"]),
        ("", ["'anthropic'", "'botocore'"]),
    ],
    ids=["sdk", "request body", "botocore", "answer frames", "root"],
)
def test_the_model_refuses_to_send_while_the_sdk_would_log_the_request(caplog, at_debug, named):
    caplog.set_level(logging.DEBUG, logger=at_debug or None)
    endpoint = ScriptedEndpoint([Streamed('{"fields": [], "groups": []}')])
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    with pytest.raises(LoggerAtDebug) as raised:
        ClaudeOnBedrock(client=endpoint.client()).ask(
            instructions="Read.", pages=[page], schema={"type": "object"}, effort="high"
        )
    message = str(raised.value)
    # It names each logger to quiet, and no child that only inherits its level.
    assert re.findall(r"'[a-z._]+'", message.split(";")[0]) == named
    assert all(word in message for word in ["DEBUG", "setLevel", "ANTHROPIC_LOG"])
    assert endpoint.requests == []


def test_with_the_sdk_loggers_at_info_a_request_goes_through_under_a_debug_root(caplog):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.INFO, logger="anthropic")
    caplog.set_level(logging.INFO, logger="botocore")
    endpoint = ScriptedEndpoint([Streamed('{"fields": [], "groups": []}')])
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    answer = ClaudeOnBedrock(client=endpoint.client()).ask(
        instructions="Read.", pages=[page], schema={"type": "object"}, effort="high"
    )
    assert answer.data == {"fields": [], "groups": []}
    assert len(endpoint.requests) == 1


@pytest.mark.parametrize("ask", [VisionModel.ask, ClaudeOnBedrock.ask, ScriptedModel.ask])
def test_every_request_sets_its_effort_on_purpose(ask):
    assert inspect.signature(ask).parameters["effort"].default is inspect.Parameter.empty


ANSWER = '{"fields": [], "groups": []}'


def _ask(endpoint: ScriptedEndpoint) -> ModelAnswer:
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    return ClaudeOnBedrock(client=endpoint.client()).ask(
        instructions="Read.", pages=[page], schema={"type": "object"}, effort="high"
    )


@pytest.mark.parametrize(
    "first",
    [
        Streamed(ANSWER, cut_after_start=True),
        httpx2.ConnectError("refused"),
        httpx2.ReadTimeout("silent"),
    ],
    ids=["dropped mid-stream", "no connection", "timed out"],
)
def test_a_connection_failure_is_tried_once_more(first):
    endpoint = ScriptedEndpoint([first, Streamed(ANSWER)])
    assert _ask(endpoint).data == {"fields": [], "groups": []}
    assert len(endpoint.requests) == 2


def test_two_connection_failures_give_a_model_error_with_nothing_behind_it():
    cut = Streamed(ANSWER, cut_after_start=True)
    endpoint = ScriptedEndpoint([cut, cut, Streamed(ANSWER)])
    with pytest.raises(ModelError) as raised:
        _ask(endpoint)
    assert len(endpoint.requests) == 2
    assert str(raised.value) == "the model request failed: RemoteProtocolError"
    assert raised.value.__cause__ is None and raised.value.__context__ is None


@pytest.mark.parametrize("status", [400, 503])
def test_a_status_error_is_not_tried_again_here(status):
    endpoint = ScriptedEndpoint([Status(status, "invented"), Streamed(ANSWER)])
    with pytest.raises(ModelError) as raised:
        _ask(endpoint)
    assert raised.value.status == status and len(endpoint.requests) == 1


def test_a_403_is_tried_once_more():
    # A request signed while the credentials refresh can carry a new key and an old secret.
    endpoint = ScriptedEndpoint([Status(403, "signature does not match"), Streamed(ANSWER)])
    assert _ask(endpoint).data == {"fields": [], "groups": []}
    assert len(endpoint.requests) == 2


def test_two_403s_give_a_model_error_with_that_status_and_nothing_behind_it():
    denied = Status(403, "INVENTED PAGE TEXT echoed back")
    endpoint = ScriptedEndpoint([denied, denied, Streamed(ANSWER)])
    with pytest.raises(ModelError) as raised:
        _ask(endpoint)
    assert raised.value.status == 403 and len(endpoint.requests) == 2
    assert "INVENTED" not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__context__ is None


@pytest.mark.parametrize(
    ("error", "tries"),
    [(RuntimeError("INVENTED PAGE TEXT"), 2), (_status_error(), 1)],
    ids=["any other class", "status"],
)
def test_only_a_status_error_is_spared_the_second_try(error, tries):
    messages = _StreamedMessages(error=error, fail_at="final")
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    with pytest.raises(ModelError) as raised:
        _model_with(messages).ask(
            instructions="Read.", pages=[page], schema={"type": "object"}, effort="high"
        )
    assert len(messages.requests) == tries
    assert "INVENTED" not in str(raised.value) and raised.value.__context__ is None


@pytest.mark.parametrize(
    ("headers", "request_id"),
    [
        ({"x-amzn-RequestId": "invented-aws-id"}, "invented-aws-id"),
        ({"request-id": "req_invented"}, "req_invented"),
        ({"x-amzn-RequestId": "invented-aws-id", "request-id": "req_invented"}, "invented-aws-id"),
        ({}, None),
    ],
    ids=["aws", "anthropic", "both", "none"],
)
def test_an_answer_carries_the_endpoints_request_id(headers, request_id):
    endpoint = ScriptedEndpoint([Streamed(ANSWER, headers=headers)])
    assert _ask(endpoint).request_id == request_id


@pytest.mark.parametrize("stop_reason", ["end_turn", "refusal", "max_tokens"])
def test_every_kind_of_answer_carries_the_request_id(stop_reason):
    response = SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="text", text="{}")],
        usage=SimpleNamespace(input_tokens=50, output_tokens=7),
    )
    assert parse_response(response, "invented-id").request_id == "invented-id"
    assert parse_response(response).request_id is None


def test_an_answer_from_a_retried_request_carries_the_id_of_the_try_that_answered():
    endpoint = ScriptedEndpoint(
        [
            Streamed(ANSWER, cut_after_start=True, headers={"x-amzn-RequestId": "first"}),
            Streamed(ANSWER, headers={"x-amzn-RequestId": "second"}),
        ]
    )
    assert _ask(endpoint).request_id == "second"


def test_a_failed_request_keeps_the_endpoints_id_for_it():
    refused = Status(400, "invented", headers={"x-amzn-RequestId": "invented-failed-id"})
    with pytest.raises(ModelError) as raised:
        _ask(ScriptedEndpoint([refused]))
    assert raised.value.request_id == "invented-failed-id"
    # The ID is the endpoint's own name for the request, and is not put in the message.
    assert "invented-failed-id" not in str(raised.value)
    # A model knows of no steps: the reader that raises the error fills them in.
    assert raised.value.steps == []


def test_a_request_that_failed_twice_keeps_the_id_of_its_last_try():
    denied = [Status(403, "invented", headers={"request-id": name}) for name in ("one", "two")]
    with pytest.raises(ModelError) as raised:
        _ask(ScriptedEndpoint(denied))
    assert (raised.value.status, raised.value.request_id) == (403, "two")


def test_a_failure_the_endpoint_reports_mid_stream_keeps_the_id_of_its_stream():
    failing = Streamed(
        ANSWER,
        exception_after_start="modelStreamErrorException",
        headers={"x-amzn-RequestId": "invented-stream-id"},
    )
    with pytest.raises(ModelError) as raised:
        _ask(ScriptedEndpoint([failing, failing]))
    assert (raised.value.status, raised.value.request_id) == (None, "invented-stream-id")


def test_a_failure_with_no_response_has_no_request_id():
    refused = Status(400, "invented", headers={"x-amzn-RequestId": "invented-failed-id"})
    with pytest.raises(ModelError) as raised:
        _ask(ScriptedEndpoint([httpx2.ConnectError("refused"), httpx2.ConnectError("refused")]))
    assert raised.value.request_id is None
    # Nor does a later failure with no response keep the ID of an earlier try.
    with pytest.raises(ModelError) as raised:
        _ask(ScriptedEndpoint([Status(403, "x", headers=refused.headers), httpx2.ReadTimeout("x")]))
    assert (raised.value.status, raised.value.request_id) == (None, None)


def test_a_failure_the_endpoint_reports_mid_stream_is_tried_once_more():
    endpoint = ScriptedEndpoint(
        [Streamed(ANSWER, exception_after_start="throttlingException"), Streamed(ANSWER)]
    )
    assert _ask(endpoint).data == {"fields": [], "groups": []}
    assert len(endpoint.requests) == 2


def test_two_mid_stream_failures_give_a_model_error_without_the_streams_status():
    failing = Streamed(ANSWER, exception_after_start="modelStreamErrorException")
    endpoint = ScriptedEndpoint([failing, failing])
    with pytest.raises(ModelError) as raised:
        _ask(endpoint)
    # The stream's own response said 200, which is no status of the failure.
    assert raised.value.status is None and "status" not in str(raised.value)
    assert len(endpoint.requests) == 2


def _holds(value, needles: list[str], png: bytes) -> bool:
    """Whether a value, or anything inside it, holds one of the needles or the page image."""
    if isinstance(value, str):
        return any(needle in value for needle in needles)
    if isinstance(value, bytes | bytearray):
        return png in value
    if isinstance(value, dict):
        return any(_holds(k, needles, png) or _holds(v, needles, png) for k, v in value.items())
    if isinstance(value, list | tuple | set | frozenset):
        return any(_holds(item, needles, png) for item in value)
    if isinstance(value, Page):
        return _holds(value.png, needles, png)
    return False


def test_a_failed_ask_leaves_no_page_content_in_its_frame():
    # Error trackers record the local variables of every frame in a traceback.
    page = load_file(make_pdf([(850, 1100)], text="INVENTED")).pages[0]
    instructions = "Read the document titled INVENTED TITLE."
    endpoint = ScriptedEndpoint([Status(400, "invented")])
    with pytest.raises(ModelError) as raised:
        ClaudeOnBedrock(client=endpoint.client()).ask(
            instructions=instructions, pages=[page], schema={"type": "object"}, effort="high"
        )
    needles = [base64.b64encode(page.png).decode()[200:260], instructions]
    traceback = raised.value.__traceback__
    frames = []
    while traceback is not None:
        if traceback.tb_frame.f_code.co_name == "ask":
            frames.append(traceback.tb_frame)
        traceback = traceback.tb_next
    assert frames, "the traceback has no frame of ask"
    for frame in frames:
        held = [name for name, value in frame.f_locals.items() if _holds(value, needles, page.png)]
        assert held == []


THREADS = 8


def _in_threads(work) -> list:
    """Run `work(n)` for n in 0..THREADS-1, each in its own thread; return what each gave or
    raised, in order of n."""
    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        futures = [pool.submit(work, n) for n in range(THREADS)]
        return [future.exception() or future.result() for future in futures]


def test_one_adapter_answers_eight_threads_at_once_each_with_its_own_answer():
    # Every request after the first, which runs alone, waits at the barrier until all eight
    # are in flight, so they overlap.
    in_flight = threading.Barrier(THREADS, timeout=10)

    def reply(body: dict) -> Streamed:
        sentinel = body["messages"][1]["content"].removeprefix("Read sentinel ")
        if sentinel != "first":
            in_flight.wait()
        return Streamed(json.dumps({"sentinel": sentinel}), headers={"request-id": sentinel})

    endpoint = ScriptedEndpoint(reply)
    model = ClaudeOnBedrock(client=endpoint.client())
    page = load_file(make_pdf([(850, 1100)])).pages[0]

    def ask(n: int) -> ModelAnswer:
        return model.ask(
            instructions=f"Read sentinel S{n}",
            pages=[page],
            schema={"type": "object"},
            effort="high",
        )

    model.ask(instructions="Read sentinel first", pages=[page], schema={}, effort="high")
    answers = _in_threads(ask)
    assert [answer.data for answer in answers] == [{"sentinel": f"S{n}"} for n in range(THREADS)]
    assert [answer.request_id for answer in answers] == [f"S{n}" for n in range(THREADS)]
    assert len(endpoint.requests) == THREADS + 1


def test_the_debug_guard_refuses_in_every_thread(caplog):
    caplog.set_level(logging.DEBUG, logger="anthropic")
    endpoint = ScriptedEndpoint(lambda body: Streamed(ANSWER))
    model = ClaudeOnBedrock(client=endpoint.client())
    page = load_file(make_pdf([(850, 1100)])).pages[0]

    def ask(n: int) -> ModelAnswer:
        return model.ask(
            instructions=f"Read sentinel S{n}",
            pages=[page],
            schema={"type": "object"},
            effort="high",
        )

    raised = _in_threads(ask)
    assert all(type(error) is LoggerAtDebug for error in raised)
    assert endpoint.requests == []


def test_the_scripted_model_answers_by_what_it_is_asked():
    model = ScriptedModel(lambda call: {"pages": call.page_numbers, "said": call.instructions})
    pages = load_file(make_pdf([(425, 550)] * 3)).pages

    def ask(n: int) -> ModelAnswer:
        return model.ask(
            instructions=f"S{n}", pages=pages[n % 3 :], schema={"type": "object"}, effort="high"
        )

    answers = _in_threads(ask)
    assert [answer.data for answer in answers] == [
        {"pages": [p.number for p in pages[n % 3 :]], "said": f"S{n}"} for n in range(THREADS)
    ]
    assert sorted(call.instructions for call in model.calls) == sorted(
        f"S{n}" for n in range(THREADS)
    )


class _CountedLock:
    """A lock that counts every thread that comes to take it, so a test can see threads wait."""

    def __init__(self):
        self._lock = threading.Lock()
        self._count = threading.Lock()
        self.comers = 0

    def __enter__(self):
        with self._count:
            self.comers += 1
        self._lock.acquire()

    def __exit__(self, *exc):
        self._lock.release()


def _first_held_then_together(first: Streamed | Status):
    """A reply function, and what it saw. The first request is held in the endpoint until the
    test releases it; the rest wait at a barrier until all of them are in flight at once."""
    seen = {"entered": 0}
    lock = threading.Lock()
    release = threading.Event()
    rest_together = threading.Barrier(THREADS - 1, timeout=10)

    def reply(body: dict) -> Streamed | Status:
        with lock:
            seen["entered"] += 1
            is_first = seen["entered"] == 1
        if is_first:
            release.wait(timeout=10)
            return first
        rest_together.wait()
        return Streamed(ANSWER)

    return reply, seen, release


def _ask_in_threads(model: ClaudeOnBedrock, seen: dict, release: threading.Event) -> list:
    """Ask from eight threads at once. Wait until the first request is held in the endpoint
    and every thread has come to the adapter's first-request lock, or until a second request
    has reached the endpoint; note how many requests the endpoint had then; release the first."""
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    model._first_lock = waiting = _CountedLock()

    def ask(n: int) -> ModelAnswer:
        return model.ask(
            instructions=f"Read sentinel S{n}",
            pages=[page],
            schema={"type": "object"},
            effort="high",
        )

    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        futures = [pool.submit(ask, n) for n in range(THREADS)]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (
            seen["entered"] >= 2 or (seen["entered"] == 1 and waiting.comers == THREADS)
        ):
            time.sleep(0.01)
        seen["while_first_held"] = seen["entered"]
        release.set()
        return [future.exception() or future.result() for future in futures]


def test_a_fresh_adapters_first_request_runs_alone_and_the_rest_side_by_side():
    reply, seen, release = _first_held_then_together(Streamed(ANSWER))
    model = ClaudeOnBedrock(client=ScriptedEndpoint(reply).client())
    outcomes = _ask_in_threads(model, seen, release)
    assert seen["while_first_held"] == 1
    # The barrier in the reply let the other seven through only once all were in flight.
    assert all(outcome.data == {"fields": [], "groups": []} for outcome in outcomes)


def test_a_failed_first_request_leaves_the_rest_side_by_side():
    reply, seen, release = _first_held_then_together(Status(400, "invented"))
    model = ClaudeOnBedrock(client=ScriptedEndpoint(reply).client())
    outcomes = _ask_in_threads(model, seen, release)
    assert seen["while_first_held"] == 1
    assert sum(isinstance(outcome, ModelError) for outcome in outcomes) == 1
    assert sum(isinstance(outcome, ModelAnswer) for outcome in outcomes) == THREADS - 1


def test_a_request_the_debug_guard_refused_does_not_count_as_the_first(caplog):
    reply, seen, release = _first_held_then_together(Streamed(ANSWER))
    model = ClaudeOnBedrock(client=ScriptedEndpoint(reply).client())
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    caplog.set_level(logging.DEBUG, logger="anthropic")
    with pytest.raises(LoggerAtDebug):
        model.ask(instructions="Read it", pages=[page], schema={}, effort="high")
    caplog.set_level(logging.INFO, logger="anthropic")
    assert seen["entered"] == 0
    outcomes = _ask_in_threads(model, seen, release)
    assert seen["while_first_held"] == 1
    assert all(isinstance(outcome, ModelAnswer) for outcome in outcomes)


# A caller can pass the SDK's other Bedrock client, which reaches the bedrock-mantle endpoint:
# the Messages API, answered in SSE where bedrock-runtime answers in AWS event-stream frames.
# The adapter is used as it is; the caller gives a model ID of that endpoint.
MANTLE_MODEL = "anthropic.claude-opus-5-5"


@pytest.mark.parametrize("header", ["x-amzn-RequestId", "request-id"])
def test_a_mantle_client_passed_in_sends_a_messages_api_request_and_reads_the_sse_answer(header):
    endpoint = ScriptedEndpoint([Streamed(ANSWER, headers={header: "invented-id"})])
    client = endpoint.mantle_client()
    assert str(client.base_url).startswith("https://bedrock-mantle.us-east-2.api.aws/anthropic")
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    answer = ClaudeOnBedrock(client=client, model=MANTLE_MODEL).ask(
        instructions="Read.", pages=[page], schema={"type": "object"}, effort="high"
    )
    assert answer == ModelAnswer(
        data={"fields": [], "groups": []},
        declined=False,
        input_tokens=50,
        output_tokens=7,
        request_id="invented-id",
    )
    # The Messages API takes the model ID and the stream flag in the body; bedrock-runtime
    # takes both in the URL. Nothing else is added to what the adapter builds.
    (body,) = endpoint.requests
    assert body == {
        **build_request(
            instructions="Read.",
            pages=[page],
            schema={"type": "object"},
            effort="high",
            model=MANTLE_MODEL,
            max_tokens=32000,
        ),
        "stream": True,
    }


def test_a_mantle_client_passed_in_with_tracing_on_is_refused():
    traced = anthropic.AnthropicBedrockMantle(aws_region="us-east-2", api_key="invented")
    assert traced.open_telemetry["traces"]["enabled"]
    with pytest.raises(MedstructError) as raised:
        ClaudeOnBedrock(client=traced, model=MANTLE_MODEL)
    assert "open_telemetry=False" in str(raised.value)


@pytest.mark.parametrize(
    "first",
    [
        Status(403, "signature does not match"),
        Streamed(ANSWER, exception_after_start="overloaded_error"),
        Streamed(ANSWER, cut_after_start=True),
    ],
    ids=["a 403", "a failure reported mid-stream", "dropped mid-stream"],
)
def test_with_a_mantle_client_a_failure_is_tried_once_more(first):
    endpoint = ScriptedEndpoint([first, Streamed(ANSWER)])
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    answer = ClaudeOnBedrock(client=endpoint.mantle_client(), model=MANTLE_MODEL).ask(
        instructions="Read.", pages=[page], schema={"type": "object"}, effort="high"
    )
    assert answer.data == {"fields": [], "groups": []}
    assert len(endpoint.requests) == 2


def test_with_a_mantle_client_the_first_request_runs_alone_and_the_rest_side_by_side():
    reply, seen, release = _first_held_then_together(Streamed(ANSWER))
    model = ClaudeOnBedrock(client=ScriptedEndpoint(reply).mantle_client(), model=MANTLE_MODEL)
    outcomes = _ask_in_threads(model, seen, release)
    assert seen["while_first_held"] == 1
    assert all(outcome.data == {"fields": [], "groups": []} for outcome in outcomes)
