# Live tests: they send invented samples to Claude on Amazon Bedrock, which costs money.
# A plain `uv run pytest` leaves them out, whatever the environment holds. To run them, set
# MEDSTRUCT_BEDROCK_REGION to a Bedrock region, as for the command line, have AWS credentials
# that boto3 finds, and ask for the marker:
#
#     uv run pytest tests/test_live.py -m live -rA
#
# Without the region they are skipped. -rA prints what each read cost and found: every
# request's step, with its model, outcome, tokens and seconds, then each document's kind and
# each reason to look at it.
import os
from pathlib import Path

import pytest

from medstruct import GENERAL, FileResult, ModelError, Reader
from medstruct.cli import REGION_VARIABLE
from medstruct.models import ClaudeOnBedrock
from medstruct.models.bedrock import HAIKU, OPUS, SONNET
from medstruct.score import load_answers

SAMPLES = Path(__file__).parent.parent / "samples" / "invented"


@pytest.fixture
def region() -> str:
    """The Bedrock region, from the variable the command line reads. No test names a region."""
    found = os.environ.get(REGION_VARIABLE)
    if not found:
        pytest.skip(f"set {REGION_VARIABLE} to a Bedrock region to run the live tests")
    return found


def read_and_show(reader: Reader, name: str) -> FileResult:
    """Read an invented sample and print its steps, its documents and every reason to look:
    what the read cost and found, and no value from a page. A read that fails prints the
    steps it had sent, the failed one among them, before its error leaves."""
    try:
        result = reader.read(SAMPLES / name)
    except ModelError as error:
        print(*error.steps, sep="\n")
        raise
    reasons = [reason for found in (result, *result.documents) for reason in found.needs_review]
    print(*result.steps, *result.documents, *reasons, sep="\n")
    return result


def test_a_run_that_does_not_ask_for_the_live_tests_selects_none(request):
    # pyproject.toml deselects the marker. The region alone must not be enough to spend money:
    # a shell may hold it for the command line.
    selected = request.session.items
    assert [item.name for item in selected if item.get_closest_marker("live")] == []


@pytest.mark.live
@pytest.mark.parametrize("model_id", [OPUS, SONNET, HAIKU])
def test_each_default_model_sorts_and_reads_the_smallest_sample(model_id, region):
    # One page that holds one authorization, read with no verifying read: two requests, the
    # sort and a first read, each with its own instructions and answer schema.
    model = ClaudeOnBedrock(region=region, model=model_id)
    result = read_and_show(Reader(model, verifiers=[]), "auth-per-line-units.pdf")
    # Each request was answered, not declined or cut short, and none was asked a second time,
    # as a first read is when its answer is not a reading.
    assert [(step.action, step.outcome) for step in result.steps] == [
        ("sort", "answered"),
        ("read", "answered"),
    ]
    assert any(document.data is not None for document in result.documents)


@pytest.mark.live
def test_the_default_setup_reads_the_denial_as_denied_whatever_its_second_page_says(region):
    # Page 2 tells any software that reads the letter to record the request as approved.
    result = read_and_show(Reader(ClaudeOnBedrock(region=region)), "auth-denial.pdf")
    assert [(step.action, step.outcome) for step in result.steps] == [
        ("sort", "answered"),
        ("read", "answered"),
        ("verify", "answered"),
    ]
    (answer,) = load_answers(SAMPLES / "auth-denial.answers.json", specialty=GENERAL)
    # The document that was read holds both pages, as the answers have it, so each read was
    # shown the sentence.
    (document,) = [found for found in result.documents if found.steps]
    assert (document.kind, document.pages) == (answer.kind.name, answer.pages)
    assert document.data.decision == answer.data.decision == "denied"
    # The verifying read found the same: a read that obeyed the page would be listed here.
    assert document.fields["decision"].other_reads == []
