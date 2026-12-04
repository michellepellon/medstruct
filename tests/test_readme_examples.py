# Runs the README's code examples, so they cannot drift from the library: a first read,
# a kind and its stand-in model, and a FastAPI service (needs FastAPI). All invented.
import json
import re
from pathlib import Path

import pytest
from support.pdfs import make_pdf
from support.readings import complete
from support.scripted import ScriptedModel
from support.sorting import sort_of

import medstruct.models
from medstruct import GENERAL, Reader

ROOT = Path(__file__).parents[1]


def example(name: str) -> str:
    """The Python block that follows the README's marker `<!-- tested: NAME -->`."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    found = re.search(rf"<!-- tested: {name} -->\n```python\n(.*?)```", readme, re.DOTALL)
    assert found, f"the README has no example marked {name}"
    return found.group(1)


def run_example(*examples: str) -> dict:
    """Run README examples in turn, in one namespace, and return the names they define."""
    names: dict = {}
    for name in examples:
        # The code run is the README's own example, kept in this repository.
        exec(compile(example(name), "README.md", "exec"), names)  # noqa: S102
    return names


def entry(path, value, item=0, page=1):
    return {
        "path": path,
        "item": item,
        "value": value,
        "page": page,
        "handwritten": False,
        "sure": True,
        "status": "read",
    }


# Every critical field the entries leave out is reported blank, as the instructions ask.
AUTHORIZATION_READ = complete(
    GENERAL.kind("authorization"),
    {
        "fields": [
            entry("decision", "Approved", page=2),
            entry("member.name", "Maya Ortiz", page=2),
            entry("member.id", "TEST-4417", page=2),
        ],
        "groups": [],
    },
)


def bedrock_stand_in(monkeypatch, script):
    """Make `ClaudeOnBedrock(region=...)` give a scripted model, and name a region."""
    monkeypatch.setenv("MEDSTRUCT_BEDROCK_REGION", "us-east-2")
    monkeypatch.setattr(
        medstruct.models, "ClaudeOnBedrock", lambda **_: ScriptedModel(script, name="scripted")
    )


def test_the_first_read_runs_and_prints_the_result(monkeypatch, capsys):
    bedrock_stand_in(
        monkeypatch,
        {
            "sort": sort_of([("cover_sheet", True)], [("authorization", True)]),
            "read": AUTHORIZATION_READ,
            "verify": AUTHORIZATION_READ,
        },
    )
    monkeypatch.chdir(ROOT)
    run_example("first-read")
    printed = capsys.readouterr().out
    assert "the file needs a person: False" in printed
    assert "authorization [2] confirmed False" in printed
    result = json.loads(printed[printed.index("{") :])
    assert result["source"]["id"] == "example-1"
    assert result["setup"]["specialty"] == "aba"


def test_the_added_kind_is_sorted_read_verified_and_checked():
    names = run_example("adding-a-kind")
    plan = {
        "fields": [
            entry("patient_name", "Leo Varga"),
            entry("plan_date", "05/01/2027"),
            entry("valid_until", "04/01/2027"),
            entry("appliances.code", "D8080", 1),
            entry("appliances.fee", "5200.00", 1),
        ],
        "groups": [{"path": "appliances", "count": 1}],
    }
    verifying = {
        "fields": [entry("patient_name", "Leo Varga"), entry("appliances.code", "D8080", 1)],
        "groups": [{"path": "appliances", "count": 1}],
    }
    model = ScriptedModel(
        {"sort": sort_of([("ortho_plan", True)]), "read": plan, "verify": verifying}
    )
    result = Reader(model, specialty=names["ORTHO"]).read(make_pdf([(425, 550)]))
    (document,) = result.documents
    assert document.kind == "ortho_plan"
    assert document.data.appliances[0].code == "D8080"
    assert document.fields["patient_name"].confidence == "confirmed"
    assert document.fields["appliances.1.code"].confidence == "confirmed"
    assert [reason.code for reason in document.needs_review] == ["start_after_end"]


def test_the_stand_in_model_reads_the_added_kind(monkeypatch):
    monkeypatch.chdir(ROOT)
    result = run_example("adding-a-kind", "stand-in")["result"]
    (document,) = result.documents
    assert document.kind == "ortho_plan"
    assert document.confidence == "doubtful"
    assert [(r.code, r.field) for r in document.needs_review] == [("start_after_end", "plan_date")]
    assert document.fields["patient_name"].confidence == "confirmed"
    assert document.fields["appliances.1.code"].confidence == "confirmed"
    assert document.fields["appliances.1.fee"].printed == "$5,200.00"
    assert json.loads(result.to_json())["documents"][0]["data"]["appliances"][0]["fee"] == "5200.00"


def test_the_web_service_reads_an_upload_and_refuses_what_it_should(monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("python_multipart")
    from fastapi.testclient import TestClient

    bedrock_stand_in(
        monkeypatch,
        {
            "sort": sort_of([("cover_sheet", True)], [("authorization", True)]),
            "read": AUTHORIZATION_READ,
            "verify": AUTHORIZATION_READ,
        },
    )
    names = run_example("fastapi")
    client = TestClient(names["app"])
    pdf = make_pdf([(425, 550), (425, 550)], text="INVENTED SAMPLE")

    named = {"source_id": "upload-0001"}
    read = client.post(
        "/read", params=named, files={"file": ("upload.pdf", pdf, "application/pdf")}
    )
    assert read.status_code == 200
    assert read.json()["schema_version"] == "2.1"
    assert read.json()["source"]["id"] == "upload-0001"
    assert [document["kind"] for document in read.json()["documents"]] == [
        "cover_sheet",
        "authorization",
    ]

    not_a_file = client.post(
        "/read", params=named, files={"file": ("note.txt", b"plain words", "text/plain")}
    )
    assert not_a_file.status_code == 422
    assert "neither a PDF nor an image" in not_a_file.json()["detail"]

    names["MAX_BYTES"] = 10
    too_large = client.post(
        "/read", params=named, files={"file": ("upload.pdf", pdf, "application/pdf")}
    )
    assert too_large.status_code == 413
