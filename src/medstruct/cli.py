# The medstruct command: read a file to JSON, print a kind's schema, or score a folder.
# Library errors print one line with no traceback; their messages hold no page content.
import argparse
import importlib
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from medstruct.errors import MedstructError
from medstruct.kinds import json_schema
from medstruct.models import ClaudeOnBedrock, VisionModel
from medstruct.models.bedrock import DEFAULT_MODEL
from medstruct.reader import Reader
from medstruct.result import FileResult
from medstruct.score import score_folder
from medstruct.specialty import ABA, GENERAL, Specialty

REGION_VARIABLE = "MEDSTRUCT_BEDROCK_REGION"
SPECIALTIES = {specialty.name: specialty for specialty in (GENERAL, ABA)}


def add_specialty_option(command: argparse.ArgumentParser) -> None:
    """Give a command `--specialty`. `specialty_named` finds the specialty it names."""
    command.add_argument(
        "--specialty",
        metavar="NAME",
        default=GENERAL.name,
        help=(
            "who receives the files, which sets the kinds of document and the billing codes "
            f"checked: {', '.join(SPECIALTIES)}, or module:NAME for a Specialty of your own, "
            "the dotted module and the name it has there (default: general)"
        ),
    )


def add_region_option(command: argparse.ArgumentParser) -> None:
    """Give a command `--region`, which the environment sets when the option is left out."""
    command.add_argument(
        "--region",
        default=os.environ.get(REGION_VARIABLE),
        help=f"Bedrock region (default: ${REGION_VARIABLE})",
    )


def specialty_named(parser: argparse.ArgumentParser, text: str) -> Specialty:
    """The specialty that `--specialty` names: one that ships, by its name, or `module:NAME`,
    the Specialty called NAME in the module at that dotted path. The module is imported, so
    Python must be able to find it: installed, or in a folder on PYTHONPATH.

    A text of neither form, a module that cannot be found, a name the module lacks and a name
    that is no Specialty are usage errors of this parser. An error the module itself raises
    while it is imported, a kind refused when built among them, is raised as it is.
    """
    if text in SPECIALTIES:
        return SPECIALTIES[text]
    module_name, _, name = text.partition(":")
    if not (name.isidentifier() and all(part.isidentifier() for part in module_name.split("."))):
        parser.error(f"argument --specialty: {text} is not {', '.join(SPECIALTIES)} or module:NAME")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as missing:
        # Only the module named, or a package above it. A module that it imports and that is
        # missing is its own fault, and Python says which.
        if not f"{module_name}.".startswith(f"{missing.name}."):
            raise
        module = None
    if module is None:
        parser.error(
            f"argument --specialty: the module {module_name} cannot be found: install it, or "
            "set PYTHONPATH to the folder that holds it"
        )
    if not hasattr(module, name):
        parser.error(f"argument --specialty: the module {module_name} has no {name}")
    found = getattr(module, name)
    if not isinstance(found, Specialty):
        parser.error(f"argument --specialty: {name} of the module {module_name} is not a Specialty")
    return found


def _at_least_1(text: str) -> int:
    try:
        number = int(text)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError("must be a whole number of at least 1")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="medstruct", description="Read healthcare documents into JSON."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def add_model_options(command: argparse.ArgumentParser) -> None:
        add_specialty_option(command)
        add_region_option(command)
        command.add_argument(
            "--model", metavar="ID", default=DEFAULT_MODEL, help="Bedrock model ID for every step"
        )
        command.add_argument(
            "--sort-model", metavar="ID", help="Bedrock model ID for sorting (default: --model)"
        )
        verify = command.add_mutually_exclusive_group()
        verify.add_argument(
            "--verifier",
            metavar="ID",
            action="append",
            help=(
                "a Bedrock model ID that reads the critical fields again on its own, and must "
                "agree for a value to be confirmed; give it once per verifier (default: one "
                "verifying read by --model)"
            ),
        )
        verify.add_argument(
            "--no-verify", dest="verify", action="store_false", help="read no field again"
        )
        command.add_argument(
            "--max-parallel",
            metavar="N",
            type=_at_least_1,
            default=4,
            help="requests one file sends at a time (default: 4)",
        )
        command.add_argument(
            "--no-ssn", dest="read_ssn", action="store_false", help="do not read SSNs"
        )

    read = commands.add_parser("read", help="read one file and print its JSON")
    read.add_argument("file", type=Path, help="the file, a PDF or an image")
    read.add_argument(
        "--source-id", metavar="ID", help="your own name for the file, copied into the result"
    )
    add_model_options(read)

    schema = commands.add_parser(
        "schema", help="print the JSON schema of a kind that is read, or of a whole result"
    )
    schema.add_argument(
        "kind",
        help=(
            "a kind of document whose fields the specialty reads, such as authorization, or "
            "result for the JSON a read prints"
        ),
    )
    add_specialty_option(schema)

    score = commands.add_parser(
        "score",
        help="score the files in a folder against answers",
        description=(
            "Score each file in a folder, a PDF or an image such as NAME.pdf or NAME.png, "
            "against its NAME.answers.json and print counts, never a value. A file that fails "
            "is named on stderr and the run goes on; the command exits 0 when the report is "
            "printed."
        ),
    )
    score.add_argument("folder", type=Path, help="a folder of files and answer files")
    score.add_argument(
        "--draft",
        action="store_true",
        help=(
            "write NAME.draft.json for each file with neither answers nor a draft; check it "
            "against the file and rename it to NAME.answers.json to score it"
        ),
    )
    score.add_argument("--json", action="store_true", help="print the report as one JSON object")
    score.add_argument(
        "--detail",
        metavar="FILE",
        type=Path,
        help=(
            "write one JSON line per field compared or left out: the file's and the document's "
            "places, the kind, the field's name, the outcome, the confidence and the reasons' "
            "codes, never a value or a file name"
        ),
    )
    add_model_options(score)
    return parser


def _reader(
    parser: argparse.ArgumentParser, args: argparse.Namespace, specialty: Specialty
) -> Reader:
    """The one place the command builds a reader."""
    if not args.region:
        parser.error(f"no Bedrock region: pass --region or set {REGION_VARIABLE}")

    def bedrock(model_id: str) -> VisionModel:
        return ClaudeOnBedrock(region=args.region, model=model_id)

    verifiers: list[VisionModel] | None = None
    if not args.verify:
        verifiers = []
    elif args.verifier is not None:
        verifiers = [bedrock(model_id) for model_id in args.verifier]
    return Reader(
        bedrock(args.model),
        sort_model=None if args.sort_model is None else bedrock(args.sort_model),
        verifiers=verifiers,
        specialty=specialty,
        read_ssn=args.read_ssn,
        max_parallel=args.max_parallel,
    )


def _print_failure(path: Path, error: MedstructError) -> None:
    """Name a file that was not scored on stderr. The path may hold a patient's name, so it
    goes to stderr and never into the report."""
    print(f"{path} was not scored: {error}", file=sys.stderr)


def _check_detail(path: Path | None) -> None:
    """Refuse a detail file that could not be written, without touching it, so a bad path
    costs nothing and an earlier file stays as it was."""
    if path is None:
        return
    writable = path.parent.is_dir() and os.access(path.parent, os.W_OK)
    if path.exists():
        writable = path.is_file() and os.access(path, os.W_OK)
    if not writable:
        raise MedstructError(f"{path} cannot be written")


def _write_detail(path: Path, detail: str) -> None:
    """Write the detail lines once the run has finished."""
    try:
        path.write_text(detail)
        return
    except OSError:
        pass
    raise MedstructError(f"{path} cannot be written")


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    specialty = specialty_named(parser, args.specialty)
    if args.command == "schema":
        if args.kind == "result":
            print(json.dumps(FileResult.model_json_schema(mode="serialization"), indent=2))
            return
        # A kind that is sorted but not read has no fields, and so no format to print.
        read = [of_kind.name for of_kind in specialty.kinds if of_kind.model is not None]
        if args.kind not in read:
            parser.error(
                f"argument kind: {args.kind} is not result or a kind the {specialty.name} "
                f"specialty reads: {', '.join(read)}"
            )
        print(json.dumps(json_schema(specialty.kind(args.kind)), indent=2))
    elif args.command == "read":
        reader = _reader(parser, args, specialty)
        print(reader.read(args.file, source_id=args.source_id).to_json())
    elif args.command == "score":
        if not args.folder.is_dir():
            parser.error("the folder does not exist")
        reader = _reader(parser, args, specialty)
        # Checked before any file is read, so a path that cannot be written costs nothing.
        _check_detail(args.detail)
        report = score_folder(reader, args.folder, draft=args.draft, on_failure=_print_failure)
        if args.detail is not None:
            _write_detail(args.detail, report.detail())
        print(json.dumps(report.as_dict(), indent=2) if args.json else report.as_text())


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command. Returns 0 on success, 1 for a library error, 2 for a usage error.

    `score` succeeds when it prints its report, even if some files failed to be read.
    """
    parser = _parser()
    try:
        _run(parser, parser.parse_args(argv))
    except SystemExit as stop:  # argparse stops with an int code on a usage error or --help
        return cast(int, stop.code)
    except MedstructError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0
