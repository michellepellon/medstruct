# Tests for the command line: read, schema and score, their exit codes and their output.
# A scripted model stands in for Bedrock, so no request leaves the machine.
import importlib.metadata
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from support.pdfs import make_pdf
from support.readings import complete
from support.scripted import ScriptedModel

import medstruct.cli
import medstruct.version
from medstruct import ABA, GENERAL, FileResult, Reader
from medstruct.cli import main
from medstruct.kinds import json_schema
from medstruct.models.bedrock import DEFAULT_MODEL

ROOT = Path(__file__).parent.parent


def sorted_as(kind_name):
    return {
        "pages": [
            {
                "page": 1,
                "turn": 0,
                "blank": False,
                "parts": [{"kind": kind_name, "starts_document": True, "title": "", "summary": ""}],
            }
        ]
    }


@pytest.fixture
def bedrock(monkeypatch):
    """Stands in for ClaudeOnBedrock: records how each model was built, and answers from the
    script kept under its model ID."""
    built = {"script": {}, "options": [], "models": {}}

    def build(**options):
        built["options"].append(options)
        model = ScriptedModel(built["script"].get(options["model"], []))
        built["models"][options["model"]] = model
        return model

    monkeypatch.setattr(medstruct.cli, "ClaudeOnBedrock", build)
    monkeypatch.delenv("MEDSTRUCT_BEDROCK_REGION", raising=False)
    return built


def test_the_schema_command_prints_a_kinds_format():
    done = subprocess.run(
        [sys.executable, "-m", "medstruct", "schema", "referral"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0 and "service_requested" in json.loads(done.stdout)["properties"]


def test_the_schema_command_prints_the_described_schema(capsys):
    assert main(["schema", "authorization"]) == 0
    assert json.loads(capsys.readouterr().out) == json_schema(GENERAL.kind("authorization"))


def test_the_schema_command_refuses_an_unknown_kind():
    done = subprocess.run(
        [sys.executable, "-m", "medstruct", "schema", "nonsense"], check=False, capture_output=True
    )
    assert done.returncode == 2


def test_the_schema_command_offers_only_result_and_the_kinds_that_are_read(capsys):
    # A cover sheet is sorted but not read, so it has no format to print.
    assert main(["schema", "cover_sheet"]) == 2
    printed = capsys.readouterr()
    assert printed.out == ""
    assert (
        "medstruct: error: argument kind: cover_sheet is not result or a kind the general "
        "specialty reads: authorization, referral, face_sheet\n"
    ) in printed.err


def test_read_prints_the_result_as_json(tmp_path, capsys, bedrock):
    pdf = tmp_path / "fax.pdf"
    pdf.write_bytes(make_pdf([(425, 550)]))
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("cover_sheet")]
    assert main(["read", str(pdf), "--region", "us-east-2"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["documents"][0]["kind"] == "cover_sheet"
    assert bedrock["options"] == [{"region": "us-east-2", "model": DEFAULT_MODEL}]


def test_the_region_comes_from_the_environment_and_the_model_from_a_flag(
    tmp_path, capsys, bedrock, monkeypatch
):
    pdf = tmp_path / "fax.pdf"
    pdf.write_bytes(make_pdf([(425, 550)]))
    bedrock["script"]["invented-model-id"] = [sorted_as("cover_sheet")]
    monkeypatch.setenv("MEDSTRUCT_BEDROCK_REGION", "us-west-2")
    assert main(["read", str(pdf), "--model", "invented-model-id"]) == 0
    assert bedrock["options"] == [{"region": "us-west-2", "model": "invented-model-id"}]


REFERRAL = GENERAL.kind("referral")
# A referral reading as a model that follows the instructions gives it: one value, and every
# other critical field reported blank.
READING = complete(
    REFERRAL,
    {
        "fields": [
            {
                "path": "service_requested",
                "item": 0,
                "value": "ABA therapy",
                "page": 1,
                "handwritten": False,
                "sure": True,
                "status": "read",
            }
        ],
        "groups": [],
    },
)


@pytest.mark.parametrize("command", ["read", "score"])
def test_no_verify_and_no_ssn_reach_the_reader(tmp_path, capsys, bedrock, command):
    pdf = tmp_path / "fax.pdf"
    pdf.write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text(
        json.dumps({"documents": [{"kind": "referral", "pages": [1], "data": None}]})
    )
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("referral"), READING]
    target = pdf if command == "read" else tmp_path
    argv = [command, str(target), "--region", "us-east-2", "--no-verify", "--no-ssn"]
    assert main(argv) == 0
    calls = bedrock["models"][DEFAULT_MODEL].calls
    # Without verify there is no verifying read; without SSNs the read asks for none.
    assert len(calls) == 2
    assert "coverages.subscriber_ssn" not in json.dumps(calls[1].schema)


def test_a_missing_region_is_a_usage_error_that_says_how_to_set_it(tmp_path, capsys, bedrock):
    assert main(["read", str(tmp_path / "fax.pdf")]) == 2
    error = capsys.readouterr().err
    assert "--region" in error and "MEDSTRUCT_BEDROCK_REGION" in error


def test_a_library_error_prints_its_message_and_no_traceback(tmp_path, capsys, bedrock):
    pdf = tmp_path / "fax.pdf"
    pdf.write_bytes(b"not a pdf")
    assert main(["read", str(pdf), "--region", "us-east-2"]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err == (
        "error: the file is neither a PDF nor an image in one of these formats: "
        "PNG, JPEG, TIFF, GIF, BMP, WebP\n"
    )


def test_score_prints_the_report(tmp_path, capsys, bedrock):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text(
        json.dumps({"documents": [{"kind": "cover_sheet", "pages": [1], "data": None}]})
    )
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("cover_sheet")]
    assert main(["score", str(tmp_path), "--region", "us-east-2"]) == 0
    out = capsys.readouterr().out
    assert "1 matched" in out and "fax.pdf" not in out


def test_score_of_a_folder_that_does_not_exist_is_a_usage_error(tmp_path, capsys, bedrock):
    assert main(["score", str(tmp_path / "missing"), "--region", "us-east-2"]) == 2
    assert "the folder does not exist" in capsys.readouterr().err
    assert bedrock["options"] == []


def test_score_with_draft_writes_drafts_and_no_answer_files(tmp_path, capsys, bedrock):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("cover_sheet")]
    assert main(["score", str(tmp_path), "--draft", "--region", "us-east-2"]) == 0
    assert (tmp_path / "fax.draft.json").exists()
    assert not (tmp_path / "fax.answers.json").exists()
    assert "drafts waiting: 1" in capsys.readouterr().out


def test_a_bad_answer_file_is_a_library_error(tmp_path, capsys, bedrock):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text("{")
    assert main(["score", str(tmp_path), "--region", "us-east-2"]) == 1
    assert capsys.readouterr().err.startswith("error: ")


@pytest.mark.parametrize("command", ["read", "score"])
def test_a_sort_model_and_verifiers_reach_the_reader(tmp_path, capsys, bedrock, command):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text(
        json.dumps({"documents": [{"kind": "referral", "pages": [1], "data": None}]})
    )
    bedrock["script"] = {
        "invented-sorter": [sorted_as("referral")],
        DEFAULT_MODEL: [READING],
        "invented-checker": [READING],
        "invented-auditor": [READING],
    }
    target = tmp_path / "fax.pdf" if command == "read" else tmp_path
    argv = [command, str(target), "--region", "us-east-2", "--sort-model", "invented-sorter"]
    argv += ["--verifier", "invented-checker", "--verifier", "invented-auditor"]
    assert main(argv) == 0
    assert sorted(options["model"] for options in bedrock["options"]) == [
        "invented-auditor",
        "invented-checker",
        "invented-sorter",
        DEFAULT_MODEL,
    ]
    assert all(options["region"] == "us-east-2" for options in bedrock["options"])
    assert [len(model.calls) for model in bedrock["models"].values()] == [1, 1, 1, 1]


def read_argv(tmp_path, *extra):
    pdf = tmp_path / "fax.pdf"
    pdf.write_bytes(make_pdf([(425, 550)]))
    return ["read", str(pdf), "--region", "us-east-2", *extra]


def test_by_default_the_read_model_verifies_once(tmp_path, capsys, bedrock):
    bedrock["script"][DEFAULT_MODEL] = {
        "sort": sorted_as("referral"),
        "read": READING,
        "verify": READING,
    }
    assert main(read_argv(tmp_path)) == 0
    steps = json.loads(capsys.readouterr().out)["steps"]
    assert [step["action"] for step in steps] == ["sort", "read", "verify"]
    assert [options["model"] for options in bedrock["options"]] == [DEFAULT_MODEL]


def test_no_verify_and_a_verifier_together_are_a_usage_error(tmp_path, capsys, bedrock):
    assert main(read_argv(tmp_path, "--no-verify", "--verifier", "invented-checker")) == 2
    assert bedrock["options"] == []


def test_the_second_model_option_is_gone(tmp_path, capsys, bedrock):
    assert main(read_argv(tmp_path, "--second-model", "invented-checker")) == 2


@pytest.mark.parametrize("command", ["read", "score"])
def test_the_specialty_reaches_the_reader(tmp_path, capsys, bedrock, command):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text(
        json.dumps({"documents": [{"kind": "cover_sheet", "pages": [1], "data": None}]})
    )
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("cover_sheet")]
    target = tmp_path / "fax.pdf" if command == "read" else tmp_path
    assert main([command, str(target), "--region", "us-east-2", "--specialty", "aba"]) == 0
    (call,) = bedrock["models"][DEFAULT_MODEL].calls
    assert ABA.setting in call.instructions


def test_the_specialty_is_general_by_default(tmp_path, capsys, bedrock):
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("cover_sheet")]
    assert main(read_argv(tmp_path)) == 0
    assert json.loads(capsys.readouterr().out)["setup"]["specialty"] == "general"


# A module of an adopter's own, as the README's "Adding a kind of document" has them write:
# a kind with one field, in a specialty that also holds every kind that ships.
OWN_MODULE = """
from medstruct import GENERAL, Extracted, FieldSpec, Kind, Specialty
from medstruct.kinds import Text


class Plan(Extracted):
    patient_name: Text = None


PLAN = Kind(
    "invented_plan",
    "an invented plan of care.",
    Plan,
    {"patient_name": FieldSpec("name", True, note="the patient's name.")},
    {},
    reading="An invented plan of care names its patient.",
)
CLINIC = Specialty(
    "clinic", "an invented clinic", (*GENERAL.kinds[:-1], PLAN, GENERAL.kind("other"))
)
NOT_ONE = "clinic"
"""


@pytest.fixture
def own_module(tmp_path, monkeypatch):
    """Writes a module where Python can import it, and forgets it when the test ends."""
    folder = tmp_path / "modules"
    written = []

    def write(name, source=OWN_MODULE):
        path = folder.joinpath(*name.split(".")).with_suffix(".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        parts = name.split(".")
        written.extend(".".join(parts[:count]) for count in range(1, len(parts) + 1))
        return name

    monkeypatch.syspath_prepend(str(folder))
    yield write
    for name in written:
        sys.modules.pop(name, None)


@pytest.mark.parametrize("module", ["invented_clinic", "invented_practice.kinds"])
@pytest.mark.parametrize("command", ["read", "score"])
def test_a_specialty_of_ones_own_is_named_by_its_module_and_its_name(
    tmp_path, capsys, bedrock, own_module, command, module
):
    own_module(module)
    files = tmp_path / "files"
    files.mkdir()
    (files / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (files / "fax.answers.json").write_text(
        json.dumps({"documents": [{"kind": "invented_plan", "pages": [1], "data": None}]})
    )
    bedrock["script"][DEFAULT_MODEL] = {
        "sort": sorted_as("invented_plan"),
        "read": {"fields": [], "groups": []},
        "verify": {"fields": [], "groups": []},
    }
    target = files / "fax.pdf" if command == "read" else files
    argv = [command, str(target), "--region", "us-east-2", "--specialty", f"{module}:CLINIC"]
    assert main(argv) == 0
    sort, *_ = bedrock["models"][DEFAULT_MODEL].calls
    assert "an invented clinic" in sort.instructions and "invented_plan" in sort.instructions
    if command == "read":
        printed = json.loads(capsys.readouterr().out)
        assert printed["setup"]["specialty"] == "clinic"
        assert printed["documents"][0]["kind"] == "invented_plan"


@pytest.mark.parametrize(
    ("value", "says"),
    [
        ("dental", "dental is not general, aba or module:NAME"),
        ("invented_clinic:", "invented_clinic: is not general, aba or module:NAME"),
        (":CLINIC", ":CLINIC is not general, aba or module:NAME"),
        ("invented clinic:CLINIC", "invented clinic:CLINIC is not general, aba or module:NAME"),
        (
            "invented_clinic:CLINIC.name",
            "invented_clinic:CLINIC.name is not general, aba or module:NAME",
        ),
        (".invented_clinic:CLINIC", ".invented_clinic:CLINIC is not general, aba or module:NAME"),
        ("no_such_invented_module:CLINIC", "the module no_such_invented_module cannot be found"),
        (
            "invented_clinic.nothing:CLINIC",
            "the module invented_clinic.nothing cannot be found",
        ),
        ("invented_clinic:MISSING", "the module invented_clinic has no MISSING"),
        ("invented_clinic:NOT_ONE", "NOT_ONE of the module invented_clinic is not a Specialty"),
    ],
)
def test_a_specialty_that_cannot_be_found_is_a_usage_error(
    tmp_path, capsys, bedrock, own_module, value, says
):
    own_module("invented_clinic")
    assert main(read_argv(tmp_path, "--specialty", value)) == 2
    assert f"medstruct: error: argument --specialty: {says}" in capsys.readouterr().err
    assert bedrock["options"] == []


def test_a_module_of_ones_own_that_lacks_what_it_imports_is_not_called_missing(
    tmp_path, bedrock, own_module
):
    own_module("invented_clinic", "import no_such_invented_dependency\n")
    # The module was found. What it imports was not, and Python says which.
    with pytest.raises(ModuleNotFoundError, match="no_such_invented_dependency"):
        main(read_argv(tmp_path, "--specialty", "invented_clinic:CLINIC"))


def test_a_specialty_of_ones_own_refused_when_built_says_why(tmp_path, bedrock, own_module):
    misbuilt = (
        "from medstruct import GENERAL, Specialty\n"
        'CLINIC = Specialty("clinic", "an invented clinic", GENERAL.kinds[:-1])\n'
    )
    own_module("invented_clinic", misbuilt)
    with pytest.raises(ValueError, match="specialty clinic: it needs a kind named other"):
        main(read_argv(tmp_path, "--specialty", "invented_clinic:CLINIC"))


def test_the_schema_command_prints_a_kind_of_a_specialty_of_ones_own(capsys, own_module):
    own_module("invented_clinic")
    argv = ["schema", "invented_plan", "--specialty", "invented_clinic:CLINIC"]
    assert main(argv) == 0
    assert "patient_name" in json.loads(capsys.readouterr().out)["properties"]
    # A kind of another specialty is not one of this one's.
    assert main(["schema", "invented_plan"]) == 2
    assert (
        "medstruct: error: argument kind: invented_plan is not result or a kind the general "
        "specialty reads: authorization, "
    ) in capsys.readouterr().err


def test_max_parallel_reaches_the_reader(tmp_path, capsys, bedrock, monkeypatch):
    built = []

    def recording(*args, **options):
        reader = Reader(*args, **options)
        built.append(reader)
        return reader

    monkeypatch.setattr(medstruct.cli, "Reader", recording)
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("cover_sheet")]
    assert main(read_argv(tmp_path, "--max-parallel", "1")) == 0
    assert built[0].max_parallel == 1


@pytest.mark.parametrize("value", ["0", "-2", "two"])
def test_max_parallel_below_1_is_a_usage_error(tmp_path, capsys, bedrock, value):
    assert main(read_argv(tmp_path, "--max-parallel", value)) == 2
    assert bedrock["options"] == []


def test_read_passes_the_source_id_into_the_result(tmp_path, capsys, bedrock):
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("cover_sheet")]
    assert main(read_argv(tmp_path, "--source-id", "invented-queue-item-7")) == 0
    assert json.loads(capsys.readouterr().out)["source"]["id"] == "invented-queue-item-7"


def test_the_schema_command_takes_a_specialty(capsys):
    assert main(["schema", "authorization", "--specialty", "aba"]) == 0
    assert json.loads(capsys.readouterr().out) == json_schema(ABA.kind("authorization"))


def test_schema_result_prints_the_schema_of_a_whole_result(capsys):
    assert main(["schema", "result"]) == 0
    assert json.loads(capsys.readouterr().out) == FileResult.model_json_schema(mode="serialization")


@pytest.mark.parametrize("command", ["read", "score"])
def test_the_help_says_what_a_specialty_and_a_verifier_are(capsys, command):
    with pytest.raises(SystemExit):
        medstruct.cli._parser().parse_args([command, "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "who receives the files" in help_text
    assert "general, aba, or module:NAME for a Specialty of your own" in help_text
    assert "reads the critical fields again" in help_text


def test_score_of_a_folder_with_no_file_is_a_library_error(tmp_path, capsys, bedrock):
    assert main(["score", str(tmp_path), "--region", "us-east-2"]) == 1
    printed = capsys.readouterr()
    assert printed.out == "" and printed.err.startswith("error: the folder holds no file")


def test_score_prints_the_report_and_exits_0_when_a_file_fails(tmp_path, capsys, bedrock):
    for name in ("a", "b"):
        (tmp_path / f"{name}.answers.json").write_text(
            json.dumps({"documents": [{"kind": "cover_sheet", "pages": [1], "data": None}]})
        )
    (tmp_path / "a.pdf").write_bytes(b"not a pdf")
    (tmp_path / "b.pdf").write_bytes(make_pdf([(425, 550)]))
    bedrock["script"][DEFAULT_MODEL] = [sorted_as("cover_sheet")]
    assert main(["score", str(tmp_path), "--region", "us-east-2"]) == 0
    printed = capsys.readouterr()
    assert "1 scored, 1 failed" in printed.out
    assert "a.pdf" not in printed.out
    assert printed.err == (
        f"{tmp_path / 'a.pdf'} was not scored: the file is neither a PDF nor an image in "
        "one of these formats: PNG, JPEG, TIFF, GIF, BMP, WebP\n"
    )


def test_the_help_of_score_says_it_exits_0_when_the_report_is_printed(capsys):
    with pytest.raises(SystemExit):
        medstruct.cli._parser().parse_args(["score", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "exits 0 when the report is printed" in help_text


def test_the_version_is_the_one_pyproject_states():
    stated = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert medstruct.__version__ == stated


def test_the_version_is_0_1_0_in_pyproject_and_the_lock_file():
    stated = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    locked = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    assert stated == "0.1.0"
    assert [package["version"] for package in locked if package["name"] == "medstruct"] == [stated]


def test_without_the_packages_metadata_the_version_says_it_is_unknown(monkeypatch):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert medstruct.version._version() == "0+unknown"


SENTINEL = "QUILLZEBRA"


def sentinel_folder(folder):
    """A folder of one invented file whose name, answers and readings all hold the sentinel."""
    name = f"{SENTINEL}-file"
    (folder / f"{name}.pdf").write_bytes(make_pdf([(425, 550)]))
    (folder / f"{name}.answers.json").write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "kind": "referral",
                        "pages": [1],
                        "data": {
                            "service_requested": f"{SENTINEL} answer",
                            "priority": f"{SENTINEL} priority",
                        },
                        "unsure": ["priority"],
                    }
                ]
            }
        )
    )

    def entry(path, value):
        return {
            "path": path,
            "item": 0,
            "value": value,
            "page": 1,
            "handwritten": False,
            "sure": True,
            "status": "read",
        }

    read = [entry("service_requested", f"{SENTINEL} read"), entry("priority", f"{SENTINEL} other")]
    verify = [entry("service_requested", f"{SENTINEL} verify")]
    return {
        "sort": sorted_as("referral"),
        "read": complete(REFERRAL, {"fields": read, "groups": []}),
        "verify": complete(REFERRAL, {"fields": verify, "groups": []}),
    }


def test_score_json_prints_the_whole_report_as_one_object(tmp_path, capsys, bedrock):
    bedrock["script"][DEFAULT_MODEL] = sentinel_folder(tmp_path)
    assert main(["score", str(tmp_path), "--region", "us-east-2", "--json"]) == 0
    out = capsys.readouterr().out
    printed = json.loads(out)
    assert printed["files"] == 1 and printed["not_scored"] == 1
    assert printed["by_reason"]["reads_disagree"] == {"fields": 1, "wrong": 1}
    assert printed["unflagged_critical"]["fields"] == 0
    assert SENTINEL not in out


def test_score_detail_writes_one_line_per_field_and_no_value_or_name(tmp_path, capsys, bedrock):
    folder = tmp_path / "files"
    folder.mkdir()
    bedrock["script"][DEFAULT_MODEL] = sentinel_folder(folder)
    detail = tmp_path / "detail.jsonl"
    assert main(["score", str(folder), "--region", "us-east-2", "--detail", str(detail)]) == 0
    printed = capsys.readouterr()
    written = detail.read_text()
    lines = [json.loads(line) for line in written.splitlines()]
    assert [(line["field"], line["outcome"]) for line in lines] == [
        ("priority", "not_scored"),
        ("service_requested", "wrong"),
    ]
    for text in (written, printed.out, printed.err):
        assert SENTINEL not in text


def test_a_run_that_fails_leaves_an_earlier_detail_file_as_it_was(tmp_path, capsys, bedrock):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text("{")
    detail = tmp_path / "detail.jsonl"
    detail.write_text("an earlier run's lines\n")
    argv = ["score", str(tmp_path), "--region", "us-east-2", "--detail", str(detail)]
    assert main(argv) == 1
    assert detail.read_text() == "an earlier run's lines\n"
    detail.unlink()
    assert main(argv) == 1
    assert not detail.exists()


def test_a_detail_file_that_cannot_be_written_stops_the_run_before_any_read(
    tmp_path, capsys, bedrock
):
    (tmp_path / "fax.pdf").write_bytes(make_pdf([(425, 550)]))
    (tmp_path / "fax.answers.json").write_text(
        json.dumps({"documents": [{"kind": "cover_sheet", "pages": [1], "data": None}]})
    )
    detail = tmp_path / "missing" / "detail.jsonl"
    argv = ["score", str(tmp_path), "--region", "us-east-2", "--detail", str(detail)]
    assert main(argv) == 1
    assert capsys.readouterr().err == f"error: {detail} cannot be written\n"
    assert all(model.calls == [] for model in bedrock["models"].values())
