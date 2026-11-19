# Tests for the tool that compares setups of models on one folder: its parsing, its
# arithmetic and its table, with scripted models and invented files only.
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from support.pdfs import make_pdf
from support.readings import complete
from support.scripted import ScriptedModel

from medstruct import GENERAL, Reader
from medstruct.score import DocumentOutcome, FieldOutcome, ScoreReport
from medstruct.stats import upper_bound

ROOT = Path(__file__).parent.parent
_spec = importlib.util.spec_from_file_location(
    "compare_setups", ROOT / "tools" / "compare_setups.py"
)
compare_setups = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compare_setups)
Setup = compare_setups.NamedSetup


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("big:read=model-a", Setup("big", "model-a")),
        ("s_1:read=model-a,sort=model-b", Setup("s_1", "model-a", sort="model-b")),
        (
            "mix:read=model-a,verify=model-b+model-c",
            Setup("mix", "model-a", verify=("model-b", "model-c")),
        ),
        ("none:read=model-a,verify=", Setup("none", "model-a", verify=())),
        ("colon:read=vendor.model-v1:0", Setup("colon", "vendor.model-v1:0")),
        (
            "order:verify=model-b,read=model-a",
            Setup("order", "model-a", verify=("model-b",)),
        ),
    ],
)
def test_a_setup_is_parsed(text, expected):
    assert compare_setups.parse_setup(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "read=model-a",
        ":read=model-a",
        "a b:read=model-a",
        "../up:read=model-a",
        "big:sort=model-a",
        "big:read=",
        "big:read=model-a,read=model-b",
        "big:read=model-a,check=model-b",
        "big:read=model-a,model-b",
        "big:read=model-a,sort=",
        "big:read=model-a,verify=model-b++model-c",
    ],
)
def test_a_setup_that_does_not_fit_the_form_is_refused(text):
    with pytest.raises(ValueError):
        compare_setups.parse_setup(text)


def test_a_setup_knows_every_model_it_asks():
    assert Setup("a", "m1").models() == {"m1"}
    assert Setup("a", "m1", sort="m2", verify=()).models() == {"m1", "m2"}
    assert Setup("a", "m1", verify=("m3", "m4")).models() == {"m1", "m3", "m4"}


def test_a_price_is_parsed():
    assert compare_setups.parse_price("vendor.model-v1:0=3,15.5") == (
        "vendor.model-v1:0",
        3.0,
        15.5,
    )


@pytest.mark.parametrize("text", ["model", "=3,15", "model=3", "model=3,x", "model=-1,2"])
def test_a_price_that_does_not_fit_the_form_is_refused(text):
    with pytest.raises(ValueError):
        compare_setups.parse_price(text)


# Reference p-values from SciPy 1.18.1, run outside the project with
# `uv run --no-project --with scipy python`:
# `scipy.stats.binomtest(first_only, first_only + other_only, 0.5).pvalue`.
@pytest.mark.parametrize(
    ("first_only", "other_only", "expected"),
    [
        (3, 1, 0.625),
        (10, 0, 0.001953125),
        (5, 5, 1.0),
        (7, 2, 0.1796875),
        (12, 30, 0.007915897334896727),
        (1, 0, 1.0),
        (0, 4, 0.125),
        (40, 25, 0.08168153394154003),
        (0, 0, 1.0),
    ],
)
def test_the_exact_mcnemar_test_matches_an_independent_implementation(
    first_only, other_only, expected
):
    assert compare_setups.mcnemar(first_only, other_only) == pytest.approx(expected, rel=1e-12)


def line(file, document, field, outcome, *, critical=True, pages=(1,), reasons=()):
    return FieldOutcome(
        file=file,
        document=document,
        kind="authorization",
        field=field,
        critical=critical,
        outcome=outcome,
        confidence="single",
        reasons=list(reasons),
        pages=list(pages),
    )


def test_every_critical_field_the_answers_or_either_setup_gave_is_paired():
    first = ScoreReport(
        fields=[
            line(1, 1, "member.id", "right"),
            line(1, 1, "member.name", "right"),
            line(1, 1, "authorized_period.end", "made_up"),
            line(1, 1, "decision", "missed"),
            line(1, 2, "member.id", "right"),
            line(2, 1, "member.id", "not_scored"),
            line(2, 1, "payer", "right", critical=False),
            line(3, 1, "member.id", "right"),
        ]
    )
    other = ScoreReport(
        fields=[
            line(1, 1, "member.id", "right"),
            line(1, 1, "member.name", "wrong"),
            line(1, 1, "decision", "missed"),
            line(1, None, "member.id", "made_up", pages=[2]),
            line(1, 2, "member.id", "missed"),
            line(2, 1, "member.id", "not_scored"),
            line(2, 1, "payer", "wrong", critical=False),
        ],
        failed_files=[3],
    )
    # By hand, critical fields only:
    #   file 1 member.id: both right.
    #   file 1 member.name: only the first right.
    #   file 1 authorized_period.end: the first made it up; the other gave none where the
    #     answers have none, so only the other is right.
    #   file 1 decision: both missed.
    #   file 1, pages 2, a document only the other made: only the first is right.
    #   file 1 document 2 member.id: the other missed it, so only the first is right.
    #   file 2 member.id: the answers mark it unsure, so it is not paired.
    #   file 3 member.id: the other failed file 3, so it is not paired.
    assert compare_setups.compare_fields(first, other) == compare_setups.PairedCounts(
        pairs=6, first_only=3, other_only=1, failed_file=1, unsure=1
    )


def document(file, place, *, unflagged=True, wrong=False, pages=(1,)):
    return DocumentOutcome(
        file=file,
        document=place,
        kind="authorization",
        pages=list(pages),
        unflagged=unflagged,
        wrong=wrong,
    )


def test_a_document_counts_against_a_setup_when_nobody_is_asked_to_look_and_it_is_wrong():
    first = ScoreReport(
        documents=[
            document(1, 1),
            document(1, 2, wrong=True),
            document(2, 1, unflagged=False, wrong=True),
            document(3, 1, wrong=True),
        ]
    )
    other = ScoreReport(
        documents=[
            document(1, 1, wrong=True),
            document(1, None, wrong=True, pages=[2]),
            document(2, 1),
        ],
        failed_files=[3],
    )
    # By hand: file 1 document 1 counts against the other alone; file 1 document 2 against
    # the first alone (the other has no such line); the document on file 1's page 2 that
    # only the other made counts against it; file 2 counts against neither, since a reason
    # sends a person to the first's document; file 3 failed under the other and is not paired.
    assert compare_setups.compare_documents(first, other) == compare_setups.PairedCounts(
        pairs=4, first_only=2, other_only=1, failed_file=1, unsure=0
    )


SENTINEL = "QUILLZEBRA"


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


SORTED = {
    "pages": [
        {
            "page": 1,
            "turn": 0,
            "blank": False,
            "parts": [
                {
                    "kind": "authorization",
                    "starts_document": True,
                    "title": f"{SENTINEL} title",
                    "summary": "",
                }
            ],
        }
    ]
}


def reading(name, *, verifying=False):
    """A reading of the member and, unless it is a verifying read of critical fields alone,
    the payer; every other critical field is reported blank, as the instructions ask."""
    fields = [entry("member.id", f"{SENTINEL}7"), entry("member.name", name)]
    if not verifying:
        fields.append(entry("payer", f"{SENTINEL} Plan"))
    return complete(GENERAL.kind("authorization"), {"fields": fields, "groups": []})


def made_up_reading():
    """The small model's reading: a wrong name, and an end date the page does not have."""
    answer = reading(f"{SENTINEL} Wrong")
    answer["fields"] = [
        entry("authorized_period.end", "2026-12-31")
        if one["path"] == "authorized_period.end"
        else one
        for one in answer["fields"]
    ]
    return answer


@pytest.fixture
def folder(tmp_path):
    """Two invented files whose names, answers and readings hold the sentinel. The large model
    reads every field right; the small one reads each member's name wrong and makes up an end
    date the answers leave blank."""
    files = tmp_path / "files"
    files.mkdir()
    for number in (1, 2):
        stem = f"{SENTINEL}-{number}"
        (files / f"{stem}.pdf").write_bytes(make_pdf([(425, 550)]))
        (files / f"{stem}.answers.json").write_text(
            json.dumps(
                {
                    "documents": [
                        {
                            "kind": "authorization",
                            "pages": [1],
                            "data": {
                                "member": {"id": f"{SENTINEL}7", "name": f"{SENTINEL} Right"},
                                "payer": f"{SENTINEL} Plan",
                            },
                        }
                    ]
                }
            )
        )
    return files


def no_name_reading():
    """The careless model's reading: it reports the member's name blank, as it does every
    critical field it was not given, so nothing says a value is missing."""
    answer = {"fields": [entry("member.id", f"{SENTINEL}7"), entry("payer", f"{SENTINEL} Plan")]}
    return complete(GENERAL.kind("authorization"), {**answer, "groups": []})


def scripted(built):
    scripts = {
        "invented-large": {
            "sort": SORTED,
            "read": reading(f"{SENTINEL} Right"),
            "verify": reading(f"{SENTINEL} Right", verifying=True),
        },
        "invented-small": {"sort": SORTED, "read": made_up_reading()},
        "invented-careless": {"sort": SORTED, "read": no_name_reading()},
    }

    def build(region, model_id):
        built.append((region, model_id))
        return ScriptedModel(scripts[model_id], name=model_id)

    return build


SETUPS = ("large:read=invented-large", "small:read=invented-small,verify=")


def run(folder, tmp_path, *extra, built=None, setups=SETUPS):
    argv = [
        str(folder),
        *setups,
        "--details",
        str(tmp_path / "details"),
        "--region",
        "us-east-2",
        *extra,
    ]
    return compare_setups.main(argv, build_model=scripted([] if built is None else built))


def rows(text):
    return [line.split() for line in text.splitlines()]


def test_the_table_compares_the_setups_on_the_same_files(folder, tmp_path, capsys):
    built = []
    assert run(folder, tmp_path, built=built) == 0
    out = capsys.readouterr().out
    # By hand. Each file's answer has two critical values, the member's ID and name. The large
    # model gives both right: 4 unflagged, 0 wrong. The small one gives the ID right, the name
    # wrong and a made-up end date: 6 unflagged, 4 wrong. Nothing carries a reason.
    large_bound = f"{100 * upper_bound(0, 4):.2f}%"
    small_bound = f"{100 * upper_bound(4, 6):.2f}%"
    table = rows(out)
    assert table[0] == [
        "setup",
        "failed",
        "silent_errors",
        "unflagged_critical",
        "at_most_wrong",
        "need_a_person",
    ]
    assert ["large", "0", "0", "4", large_bound, "0.00%"] in table
    assert ["small", "0", "4", "6", small_bound, "0.00%"] in table
    text = " ".join(out.split())
    assert (
        "silent_errors: the unflagged critical fields that are wrong. unflagged_critical: "
        "critical fields no reason points at: none on the field, its list, its whole document "
        "or its file; one is wrong when its value is wrong, made up or missed. at_most_wrong: "
        "the most of them that may be wrong, with 95% confidence; it treats each field as its "
        "own trial, and fields of one document tend to be right or wrong together, so the true "
        "rate may lie above it. need_a_person: the share of the documents found that have a "
        "reason of their own or sit in a file with one."
    ) in text
    assert "accepted" not in text
    # Each request of the scripted model takes 100 input and 10 output tokens.
    assert ["large", "invented-large", "6", "600", "60"] in table
    assert ["small", "invented-small", "4", "400", "40"] in table
    # Fields: per file the ID pairs right with right; the name and the end date the large
    # model got right (it gave no end date where the answers have none) and the small did
    # not: 6 pairs, 4 only the large got right. Documents: nobody is asked to look at either
    # of the small model's two, and each is wrong; the large model's are right.
    assert ["small", "6", "4", "0", "0.125", "0", "0"] in table
    assert ["small", "2", "2", "0", "0.5", "0", "0"] in table
    assert "fields of one document tend to be right or wrong together" in text
    assert (
        "documents: one counts against a setup when nobody is asked to look at it and it is "
        "wrong: the answers do not hold it where it sits, it was never found, or a critical "
        "field of it is wrong, made up or missed."
    ) in text
    # The last line, under every table.
    assert out.splitlines()[-1] == (
        "no correction is made for comparing several setups with the first: the more setups, "
        "the likelier that one seems to differ by chance alone."
    )
    assert built == [("us-east-2", "invented-large"), ("us-east-2", "invented-small")]


def test_a_critical_value_left_out_with_no_reason_counts_against_its_setup(
    folder, tmp_path, capsys
):
    setups = ("large:read=invented-large", "careless:read=invented-careless,verify=")
    assert run(folder, tmp_path, setups=setups) == 0
    table = rows(capsys.readouterr().out)
    # By hand. The careless model gives each member's ID and reports the name blank, and no
    # reason points at it: per file one unflagged critical field right and one missed. A value
    # nobody is asked to look for is a silent error, and makes its document wrong.
    assert ["careless", "0", "2", "4", f"{100 * upper_bound(2, 4):.2f}%", "0.00%"] in table
    # Fields: 4 pairs, the 2 names only the large model got right. Documents: 2 pairs, both
    # only the large model got right.
    assert ["careless", "4", "2", "0", "0.5", "0", "0"] in table
    assert ["careless", "2", "2", "0", "0.5", "0", "0"] in table


def test_the_table_gives_each_setups_counts_and_no_bound_where_nothing_was_counted():
    counted = ScoreReport(
        documents_read=4,
        documents_flagged=1,
        fields=[
            line(1, 1, "member.id", "right"),
            line(1, 1, "member.name", "missed"),
            line(1, 1, "decision", "wrong", reasons=["model_unsure"]),
        ],
    )
    table = rows(
        compare_setups.table(
            [(Setup("some", "m"), counted), (Setup("none", "m"), ScoreReport())], {}
        )
    )
    # One of four documents found needs a person. Two critical fields have no reason: one is
    # right and one was missed. A reason points at the wrong one, so it is not silent.
    assert ["some", "0", "1", "2", f"{100 * upper_bound(1, 2):.2f}%", "25.00%"] in table
    # A setup with nothing counted has no bound, and no share of nothing needs a person.
    assert ["none", "0", "0", "0", "none", "none"] in table


def test_each_setups_detail_lines_go_to_the_folder_named(folder, tmp_path, capsys):
    assert run(folder, tmp_path) == 0
    for name, count, wrong in (("large", 6, 0), ("small", 8, 2)):
        lines = [
            json.loads(text)
            for text in (tmp_path / "details" / f"{name}.jsonl").read_text().splitlines()
        ]
        assert len(lines) == count
        assert sum(1 for detail in lines if detail["outcome"] == "wrong") == wrong


def test_with_prices_the_table_gives_each_setups_cost(folder, tmp_path, capsys):
    prices = ["--price", "invented-large=3,15", "--price", "invented-small=1,5"]
    assert run(folder, tmp_path, *prices) == 0
    table = rows(capsys.readouterr().out)
    assert table[0][-1] == "cost"
    # 600 * 3 + 60 * 15 = 2700 dollars per million tokens; 400 * 1 + 40 * 5 = 600.
    assert ["large", "0", "0", "4"] == table[1][:4] and table[1][-1] == "$0.0027"
    assert table[2][-1] == "$0.0006"


def test_without_prices_no_cost_is_printed(folder, tmp_path, capsys):
    assert run(folder, tmp_path) == 0
    assert "$" not in capsys.readouterr().out


def test_nothing_printed_or_written_holds_a_value_or_a_file_name(folder, tmp_path, capsys):
    assert run(folder, tmp_path) == 0
    printed = capsys.readouterr()
    written = [path.read_text() for path in (tmp_path / "details").iterdir()]
    for text in [printed.out, printed.err, *written]:
        assert SENTINEL not in text and SENTINEL.lower() not in text.lower()


def test_a_model_without_a_price_stops_the_run_before_any_read(folder, tmp_path, capsys):
    built = []
    assert run(folder, tmp_path, "--price", "invented-large=3,15", built=built) == 2
    assert "no price for invented-small" in capsys.readouterr().err
    assert built == []


@pytest.mark.parametrize(
    "setups",
    [
        ["same:read=invented-large", "same:read=invented-small"],
        ["broken:check=invented-large"],
    ],
)
def test_setups_that_do_not_fit_stop_the_run_before_any_read(folder, tmp_path, capsys, setups):
    built = []
    argv = [str(folder), *setups, "--details", str(tmp_path / "d"), "--region", "us-east-2"]
    assert compare_setups.main(argv, build_model=scripted(built)) == 2
    assert built == []


def test_a_file_that_fails_is_named_on_stderr_with_its_setup_and_counted(folder, tmp_path, capsys):
    (folder / "broken.pdf").write_bytes(b"not a pdf")
    (folder / "broken.answers.json").write_text(json.dumps({"documents": []}))
    assert run(folder, tmp_path) == 0
    printed = capsys.readouterr()
    table = rows(printed.out)
    assert ["large", "1", "0", "4"] == table[1][:4]
    text = " ".join(printed.out.split())
    # Each setup failed one file, so its totals are a floor.
    assert text.count("at least; 1 failed file counted as far as known") == 2
    assert f"{folder / 'broken.pdf'} was not scored under large: " in printed.err
    assert f"{folder / 'broken.pdf'} was not scored under small: " in printed.err


def test_the_cost_of_a_setup_that_failed_files_says_it_is_at_least_that(folder, tmp_path, capsys):
    (folder / "broken.pdf").write_bytes(b"not a pdf")
    (folder / "broken.answers.json").write_text(json.dumps({"documents": []}))
    prices = ["--price", "invented-large=3,15", "--price", "invented-small=1,5"]
    assert run(folder, tmp_path, *prices) == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "at least $0.0027; 1 failed file counted as far as known" in text
    assert "at least $0.0006; 1 failed file counted as far as known" in text


def test_its_header_says_it_costs_money():
    header = " ".join((ROOT / "tools" / "compare_setups.py").read_text()[:600].split())
    assert "costs money" in header


def test_a_details_folder_that_cannot_be_made_stops_the_run_before_any_read(
    folder, tmp_path, capsys
):
    (tmp_path / "details").write_text("a file where the folder would go")
    built = []
    assert run(folder, tmp_path, built=built) == 1
    assert capsys.readouterr().err == (
        f"compare_setups: error: {tmp_path / 'details'} cannot be made\n"
    )
    assert built == []


def test_a_price_given_twice_for_one_model_is_refused(folder, tmp_path, capsys):
    built = []
    prices = ["--price", "invented-large=3,15", "--price", "invented-large=1,5"]
    assert run(folder, tmp_path, *prices, built=built) == 2
    assert "compare_setups: error: two prices for invented-large" in capsys.readouterr().err
    assert built == []


def test_every_error_has_one_prefix(folder, tmp_path, capsys):
    (tmp_path / "details").write_text("a file where the folder would go")
    assert run(folder, tmp_path) == 1
    assert capsys.readouterr().err.startswith("compare_setups: error: ")


def test_a_p_value_too_small_for_a_float_says_so():
    assert compare_setups.p_value_text(compare_setups.mcnemar(1100, 0)) == "<1e-300"
    assert compare_setups.p_value_text(0.125) == "0.125"


def test_the_specialty_option_says_what_a_specialty_is(capsys):
    with pytest.raises(SystemExit):
        compare_setups._parser().parse_args(["--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "who receives the files" in help_text
    assert "general, aba, or module:NAME for a Specialty of your own" in help_text


@pytest.fixture
def clinic(tmp_path, monkeypatch):
    """A module of an adopter's own that Python can import, holding one specialty."""
    folder = tmp_path / "modules"
    folder.mkdir()
    (folder / "invented_clinic.py").write_text(
        "from medstruct import GENERAL, Specialty\n"
        'CLINIC = Specialty("clinic", "an invented clinic", GENERAL.kinds)\n'
    )
    monkeypatch.syspath_prepend(str(folder))
    yield "invented_clinic:CLINIC"
    sys.modules.pop("invented_clinic", None)


def test_a_specialty_of_ones_own_reaches_every_setups_reader(
    folder, tmp_path, capsys, monkeypatch, clinic
):
    specialties = []

    def recording(*models, **options):
        specialties.append(options["specialty"].name)
        return Reader(*models, **options)

    monkeypatch.setattr(compare_setups, "Reader", recording)
    assert run(folder, tmp_path, "--specialty", clinic) == 0
    assert specialties == ["clinic", "clinic"]


def test_a_specialty_that_cannot_be_found_stops_the_run_before_any_read(
    folder, tmp_path, capsys, clinic
):
    built = []
    assert run(folder, tmp_path, "--specialty", "invented_clinic:MISSING", built=built) == 2
    assert (
        "compare_setups: error: argument --specialty: the module invented_clinic has no MISSING"
    ) in capsys.readouterr().err
    assert built == []
