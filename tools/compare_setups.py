# Scores one folder of checked files once per setup of models and prints one table, to
# find the cheapest setup that does the job. It calls the model endpoint: it costs money.
"""Compare setups of models on the same checked files.

This tool sends every file in the folder to the model endpoint once per setup, so it costs
money: about as much as `medstruct score` costs, times the number of setups.

    uv run python tools/compare_setups.py FOLDER SETUP [SETUP ...] --details DIR
        [--region REGION] [--specialty general|aba|module:NAME] [--price ID=IN,OUT ...]

A setup is written `name:read=ID[,sort=ID][,verify=ID+ID]`. `sort` defaults to the read
model. Without `verify`, the read model verifies once; `verify=` alone means no verifier.
For example `small:read=MODEL-A,verify=MODEL-B+MODEL-C`.

For each setup the table gives the files that failed, the silent errors, the unflagged
critical fields (critical fields no reason points at: none on the field, its list, its whole
document or its file; one is wrong when its value is wrong, made up or missed) with the most
of them that may be wrong (95% confidence), the share of the documents found that need a
person (one with a reason of its own, or in a file with a reason), and requests and tokens by
model. With `--price ID=IN,OUT`, dollars per million input and output tokens for a model,
given for every model named, it adds the cost; no price is written here. Each setup's detail
lines go to DIR/NAME.jsonl.

Each setup after the first is compared with the first by the exact McNemar test (Q.
McNemar, "Note on the sampling error of the difference between correlated proportions or
percentages", Psychometrika 12(2), 1947): the two-sided p-value of the exact binomial test
on the pairs where the two differ. It runs twice. On fields: every critical field the
answers or either setup gave a value for, paired by file, document and field; a setup that
gave no value where the answers have none is right there, and one that made a document the
answers do not hold is wrong on each of its values. Fields of one document tend to be right
or wrong together, so the test on fields may find a difference more often than it should.
On documents: one counts against a setup when nobody is asked to look at it and it is wrong:
the answers do not hold it where it sits, it was never found, or a critical field of it is
wrong, made up or missed. For each, the table gives the pairs, how many only the first got
right, how many only the other, and how many could not be paired and why: a setup failed the
file, or the answers mark the field unsure. No correction is made for comparing several
setups with the first, and the last line printed says so.

Nothing printed holds a value from a file or a file's name; a file that fails is named on
stderr.
"""

import argparse
import math
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from medstruct import MedstructError, Reader, Specialty, Usage
from medstruct.cli import (
    REGION_VARIABLE,
    add_region_option,
    add_specialty_option,
    specialty_named,
)
from medstruct.models import ClaudeOnBedrock, VisionModel
from medstruct.score import CONFIDENCE, UNFLAGGED_FIELDS, ScoreReport, score_folder, text_table

_NAME = re.compile(r"[A-Za-z0-9_-]+")


@dataclass(frozen=True)
class NamedSetup:
    """One setup as the command line names it: its name, and its models by ID. `verify` None
    means one verifying read by `read`."""

    name: str
    read: str
    sort: str | None = None
    verify: tuple[str, ...] | None = None

    def models(self) -> set[str]:
        """Every model ID the setup asks."""
        verify = (self.read,) if self.verify is None else self.verify
        return {self.read, self.sort or self.read, *verify}


def parse_setup(text: str) -> NamedSetup:
    """A setup from `name:read=ID[,sort=ID][,verify=ID+ID]`. Raises ValueError."""
    name, colon, rest = text.partition(":")
    if not colon or not _NAME.fullmatch(name):
        raise ValueError(f"{text}: a setup starts with a name of letters, digits, - or _, and :")
    values: dict[str, str] = {}
    for part in rest.split(","):
        key, equals, value = part.partition("=")
        if not equals or key not in ("read", "sort", "verify"):
            raise ValueError(f"{text}: each part is read=ID, sort=ID or verify=ID+ID")
        if key in values:
            raise ValueError(f"{text}: {key} is given twice")
        values[key] = value
    if not values.get("read"):
        raise ValueError(f"{text}: a setup needs read=ID")
    if values.get("sort") == "":
        raise ValueError(f"{text}: sort= needs a model ID")
    verify = None
    if "verify" in values:
        verify = tuple(values["verify"].split("+")) if values["verify"] else ()
        if "" in verify:
            raise ValueError(f"{text}: verify= holds an empty model ID")
    return NamedSetup(name, values["read"], values.get("sort"), verify)


def parse_price(text: str) -> tuple[str, float, float]:
    """A model ID with its dollars per million input and output tokens, from `ID=IN,OUT`.
    Raises ValueError."""
    model, equals, numbers = text.rpartition("=")
    parts = numbers.split(",")
    try:
        prices = [float(part) for part in parts]
    except ValueError:
        prices = []
    if (
        not equals
        or not model
        or len(prices) != 2
        or not all(math.isfinite(price) and price >= 0 for price in prices)
    ):
        raise ValueError(f"{text}: a price is ID=IN,OUT, two numbers of at least 0")
    return model, prices[0], prices[1]


def p_value_text(p_value: float) -> str:
    """A p-value in four significant digits, or a floor when it is too small for a float."""
    return f"{p_value:.4g}" if p_value > 0 else "<1e-300"


def mcnemar(first_only: int, other_only: int) -> float:
    """The two-sided p-value of the exact McNemar test: the exact binomial test, at one half,
    on the pairs where the two differ. 1 when they never differ."""
    differ = first_only + other_only
    tail = sum(math.comb(differ, k) for k in range(min(first_only, other_only) + 1))
    return min(1.0, 2 * tail / (1 << differ))


class PairedCounts(NamedTuple):
    """Two setups on the same things, fields or documents: how many pairs, how many only the
    first got right, how many only the other, and how many could not be paired, because a
    setup failed the file or the answers mark the field unsure."""

    pairs: int
    first_only: int
    other_only: int
    failed_file: int
    unsure: int


# A field or a document is known by its file and the answer's place in it, or, for a read
# document the answers do not hold, by its kind and pages.
Key = tuple[object, ...]


def _place(file: int, document: int | None, kind: str, pages: list[int]) -> Key:
    if document is None:
        return (file, "read", kind, tuple(pages))
    return (file, "answer", document)


def compare_fields(first: ScoreReport, other: ScoreReport) -> PairedCounts:
    """Every critical field the answers or either setup gave a value for, paired. A setup
    with no line for such a field gave no value where the answers have none, or did not make
    the document another setup made up, and is right there."""

    def states(report: ScoreReport) -> dict[Key, bool | None]:
        found: dict[Key, bool | None] = {}
        for line in report.fields:
            if line.critical:
                key = (*_place(line.file, line.document, line.kind, line.pages), line.field)
                right = None if line.outcome == "not_scored" else line.outcome == "right"
                found[key] = right if key not in found else _both(found[key], right)
        return found

    return _compare(states(first), states(other), first.failed_files, other.failed_files)


def compare_documents(first: ScoreReport, other: ScoreReport) -> PairedCounts:
    """Every document either setup's scoring judged, paired: one it found, or one of the
    answers it never found. A document counts against a setup when nobody is asked to look
    at it and it is wrong; a setup with no such document is right there."""

    def states(report: ScoreReport) -> dict[Key, bool | None]:
        found: dict[Key, bool | None] = {}
        for document in report.documents:
            key = _place(document.file, document.document, document.kind, document.pages)
            right = not (document.unflagged and document.wrong)
            found[key] = right if key not in found else _both(found[key], right)
        return found

    return _compare(states(first), states(other), first.failed_files, other.failed_files)


def _both(one: bool | None, two: bool | None) -> bool | None:
    """Two lines under one key: left out if either is, right only if both are."""
    return None if one is None or two is None else one and two


def _compare(
    first: dict[Key, bool | None],
    other: dict[Key, bool | None],
    first_failed: Sequence[int],
    other_failed: Sequence[int],
) -> PairedCounts:
    failed = set(first_failed) | set(other_failed)
    pairs = first_only = other_only = failed_file = unsure = 0
    for key in first.keys() | other.keys():
        mine, theirs = first.get(key, True), other.get(key, True)
        if key[0] in failed:
            failed_file += 1
        elif mine is None or theirs is None:
            unsure += 1
        else:
            pairs += 1
            first_only += mine and not theirs
            other_only += theirs and not mine
    return PairedCounts(pairs, first_only, other_only, failed_file, unsure)


def by_model(report: ScoreReport) -> dict[str, Usage]:
    """Requests and tokens by model, across actions."""
    totals: dict[str, Usage] = {}
    for models in report.by_action.values():
        for model, usage in models.items():
            totals[model] = totals.get(model, Usage()) + usage
    return totals


def cost(report: ScoreReport, prices: dict[str, tuple[float, float]]) -> float:
    """Dollars spent, from prices per million input and output tokens."""
    return sum(
        usage.input_tokens * prices[model][0] / 1e6 + usage.output_tokens * prices[model][1] / 1e6
        for model, usage in by_model(report).items()
    )


UNDER_THE_COUNTS = [
    "silent_errors: the unflagged critical fields that are wrong.",
    f"unflagged_critical: {UNFLAGGED_FIELDS}.",
    (
        f"at_most_wrong: the most of them that may be wrong, with {CONFIDENCE:.0%} confidence; "
        "it treats each field as its own trial, and fields of one document tend to be right or "
        "wrong together, so the true rate may lie above it."
    ),
    (
        "need_a_person: the share of the documents found that have a reason of their own or "
        "sit in a file with one."
    ),
]
ON_FIELDS = (
    "critical fields the answers or either setup gave a value for, paired by file, document "
    "and field; fields of one document tend to be right or wrong together, so this test may "
    "find a difference more often than it should; the test on documents does not rest on that."
)
ON_DOCUMENTS = (
    "documents: one counts against a setup when nobody is asked to look at it and it is "
    "wrong: the answers do not hold it where it sits, it was never found, or a critical field "
    "of it is wrong, made up or missed."
)
NO_CORRECTION = (
    "no correction is made for comparing several setups with the first: the more setups, the "
    "likelier that one seems to differ by chance alone."
)


def _share(share: float | None) -> str:
    """A share as a percentage, or `none` where nothing was counted to take a share of."""
    return "none" if share is None else f"{100 * share:.2f}%"


def table(
    results: Sequence[tuple[NamedSetup, ScoreReport]], prices: dict[str, tuple[float, float]]
) -> str:
    """The comparison as lines of text: counts, never a value."""
    headings = ["setup", "failed", "silent_errors", "unflagged_critical", "at_most_wrong"]
    headings += ["need_a_person"] + (["cost"] if prices else [])
    rows = []
    for setup, report in results:
        unflagged = report.unflagged_critical()
        documents = report.documents_read
        row: list[object] = [
            setup.name,
            report.files_failed,
            unflagged.wrong,
            unflagged.total,
            _share(unflagged.bound),
            _share(report.documents_flagged / documents if documents else None),
        ]
        if prices:
            at_least = "at least " if report.files_failed else ""
            row.append(f"{at_least}${cost(report, prices):.4f}{report.floor()}")
        rows.append(row)
    lines = text_table(headings, rows)
    lines += UNDER_THE_COUNTS
    lines += [""] + text_table(
        ["setup", "model", "requests", "input_tokens", "output_tokens", "note"],
        [
            [
                setup.name,
                model,
                usage.requests,
                usage.input_tokens,
                usage.output_tokens,
                f"at least{report.floor()}" if report.files_failed else "",
            ]
            for setup, report in results
            for model, usage in sorted(by_model(report).items())
        ],
        left=2,
    )
    if len(results) > 1:
        first_setup, first = results[0]
        headings = ["setup", "pairs", "only_first_right", "only_this_right", "p_value"]
        headings += ["not_paired_failed_file", "not_paired_unsure"]
        for title, compare in (
            (ON_FIELDS, compare_fields),
            (ON_DOCUMENTS, compare_documents),
        ):
            lines += ["", f"each setup against {first_setup.name}, exact McNemar test on {title}"]
            rows = []
            for setup, report in results[1:]:
                found = compare(first, report)
                p_value = mcnemar(found.first_only, found.other_only)
                rows.append(
                    [
                        setup.name,
                        found.pairs,
                        found.first_only,
                        found.other_only,
                        p_value_text(p_value),
                        found.failed_file,
                        found.unsure,
                    ]
                )
            lines += text_table(headings, rows)
        lines += ["", NO_CORRECTION]
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="compare_setups",
        description=(
            "Score one folder once per setup and compare them. Every setup reads every file "
            "with a model endpoint, so this costs money."
        ),
    )
    parser.add_argument("folder", type=Path, help="a folder of files and answer files")
    parser.add_argument(
        "setups",
        nargs="+",
        metavar="SETUP",
        help="name:read=ID[,sort=ID][,verify=ID+ID]; verify= alone means no verifier",
    )
    parser.add_argument(
        "--details", type=Path, required=True, help="the folder for each setup's NAME.jsonl"
    )
    parser.add_argument(
        "--price",
        action="append",
        default=[],
        metavar="ID=IN,OUT",
        help="dollars per million input and output tokens for a model; give one per model",
    )
    add_specialty_option(parser)
    add_region_option(parser)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    build_model: Callable[[str, str], VisionModel] | None = None,
) -> int:
    """Run the comparison. Returns 0 when the table is printed, 1 for a library error, 2 for
    a usage error. `build_model(region, model_id)` builds each model; by default Claude on
    Bedrock."""
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        specialty = specialty_named(parser, args.specialty)
        setups = [parse_setup(text) for text in args.setups]
        priced = [parse_price(text) for text in args.price]
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 2
    except ValueError as error:
        print(f"compare_setups: error: {error}", file=sys.stderr)
        return 2
    names = [setup.name for setup in setups]
    prices = {model: (inn, out) for model, inn, out in priced}
    twice = sorted({model for model, _, _ in priced if [m for m, _, _ in priced].count(model) > 1})
    unpriced = sorted({model for setup in setups for model in setup.models()} - prices.keys())
    problem = None
    if len(set(names)) < len(names):
        problem = "two setups have one name"
    elif twice:
        problem = f"two prices for {', '.join(twice)}"
    elif prices and unpriced:
        problem = f"no price for {', '.join(unpriced)}"
    elif not args.region:
        problem = f"no Bedrock region: pass --region or set {REGION_VARIABLE}"
    elif not args.folder.is_dir():
        problem = "the folder does not exist"
    if problem is not None:
        print(f"compare_setups: error: {problem}", file=sys.stderr)
        return 2
    build = build_model or (lambda region, model: ClaudeOnBedrock(region=region, model=model))
    # The details folder is made before any file is read, so a bad path costs nothing.
    try:
        args.details.mkdir(parents=True, exist_ok=True)
    except OSError:
        print(f"compare_setups: error: {args.details} cannot be made", file=sys.stderr)
        return 1
    results = []
    for setup in setups:
        reader = _reader(setup, lambda model: build(args.region, model), specialty)
        try:
            report = score_folder(reader, args.folder, on_failure=_failure_for(setup))
        except MedstructError as error:
            problem = str(error)
            break
        try:
            (args.details / f"{setup.name}.jsonl").write_text(report.detail())
        except OSError:
            problem = f"{args.details / setup.name}.jsonl cannot be written"
            break
        results.append((setup, report))
    if problem is not None:
        print(f"compare_setups: error: {problem}", file=sys.stderr)
        return 1
    print(table(results, prices))
    return 0


def _reader(setup: NamedSetup, build: Callable[[str], VisionModel], specialty: Specialty) -> Reader:
    """A reader for one setup, with one model built for each model ID."""
    models = {model: build(model) for model in sorted(setup.models())}
    return Reader(
        models[setup.read],
        sort_model=None if setup.sort is None else models[setup.sort],
        verifiers=None if setup.verify is None else [models[m] for m in setup.verify],
        specialty=specialty,
    )


def _failure_for(setup: NamedSetup) -> Callable[[Path, MedstructError], None]:
    """Names a file that was not scored on stderr; the path may hold a patient's name."""

    def failure(path: Path, error: MedstructError) -> None:
        print(f"{path} was not scored under {setup.name}: {error}", file=sys.stderr)

    return failure


if __name__ == "__main__":
    sys.exit(main())
