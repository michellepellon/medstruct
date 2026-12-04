# Medstruct

Medstruct turns unstructured healthcare documents into structured data. Give
it a PDF or an image, like a fax, and it finds the documents in the file,
sorts them into kinds, reads the fields of the kinds it knows, and returns
JSON.

**These files are patient records.** To read one, Medstruct sends images of
its pages to the model endpoint you choose: Claude on Amazon Bedrock, in the
AWS account and region you name. You must be allowed to send patient data to
that endpoint, under an agreement with AWS that covers it.

The default model ID is a US inference profile, `us.anthropic.claude-opus-5-5`.
Bedrock may run a request sent to it in any US region of that profile.

**ABA providers: pass `specialty=ABA`.** The default specialty is `GENERAL`,
which checks no billing code. Leave it and the ABA billing-code check is
dropped without a word.

## What it promises about patient data

You can check each of these against the code:

- Nothing from a page or an extracted value goes to a log, an error message, a
  `repr` or `str`, or a JSON schema. Printing a result shows kinds and counts.
  An error the library raises carries no earlier error that could quote a page.
- Reading a file writes no file, temporary or not.
- Page images go inline, as base64 PNG. No file upload service, no batch
  service.
- The score report holds counts and tokens. It names no value and no file.
- It refuses to send a request while the `anthropic` or `botocore` loggers
  would write at DEBUG level, and to open an image file while Pillow's `PIL`
  loggers would. It builds its Bedrock client with tracing off.

The promise covers the library's own code. Around it, mind these:

- The Anthropic SDK logs every request body, page images included, at DEBUG,
  and botocore logs every frame of the model's answer at DEBUG. Pillow logs an
  image file's own tags at DEBUG, where a scanner or a fax server may have
  written a sender or a file name. `ANTHROPIC_LOG=debug` turns the SDK's
  logging on; never set it where patient files are read. If your program logs
  at DEBUG, raise all three loggers, or a read fails with a `LoggerAtDebug`
  error that names the logger: an image file is not opened, and no request is
  sent.

  ```python
  import logging

  logging.getLogger("anthropic").setLevel(logging.INFO)
  logging.getLogger("botocore").setLevel(logging.INFO)
  logging.getLogger("PIL").setLevel(logging.INFO)
  ```

- If you pass in a Bedrock client of your own, build it with
  `open_telemetry=False`. `ClaudeOnBedrock` refuses one with tracing on.
- Some error trackers record the local variables of every stack frame when an
  error passes through. The library's frames hold page images and titles. Turn
  that capture off where patient files are read.
- A result is patient data. Besides the values, it holds the SHA-256 of the
  file and of each page, which identify the file, and your `source_id` as you
  gave it. Save results outside any git repository: this one's `.gitignore`
  covers answer files and drafts, not a result saved as `.json`.
- A result read back from JSON (`FileResult.model_validate_json`) prints no
  value. If the JSON does not fit, the `ValidationError` keeps the input in
  `errors()` and `json()`; log `str(error)`, never those.
- `medstruct read` prints the result to stdout. A draft from
  `medstruct score --draft` holds what the model read; the library writes it
  readable by its owner only.

## Install

Medstruct is not on PyPI. It needs Python 3.12 or newer and
[uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run medstruct --help
```

From another uv project, add the clone as a path dependency:
`uv add /path/to/medstruct`.

## Credentials and region

`ClaudeOnBedrock` reaches Bedrock's runtime endpoint through the Anthropic
SDK's `AnthropicBedrock` client. Credentials come from boto3's default chain,
so `AWS_PROFILE` picks a profile. The account needs access to the model in your
region. In code you pass the region, `ClaudeOnBedrock(region="us-east-2")`; the
command line takes `--region` or `MEDSTRUCT_BEDROCK_REGION`.

Outside the United States, pass an inference profile ID of your own:
`ClaudeOnBedrock(region=..., model=...)`, or `--model` on the command line.

A profile made with `aws login` needs `botocore[crt]`, or every request fails
before it reaches AWS. The repository's dev group has it; in another project,
run `uv add "botocore[crt]"`.

## A first read

<!-- tested: first-read -->
```python
import os

from medstruct import ABA, Reader
from medstruct.models import ClaudeOnBedrock

reader = Reader(ClaudeOnBedrock(region=os.environ["MEDSTRUCT_BEDROCK_REGION"]), specialty=ABA)
result = reader.read("samples/invented/auth-total-and-rate.pdf", source_id="example-1")

print("the file needs a person:", result.needs_a_person())
for document in result.documents:
    print(document.kind, document.pages, document.confidence, document.needs_a_person())
print(result.to_json())
```

`read` takes a path, the file's bytes (`bytes`, `bytearray` or `memoryview`),
or a file open for reading in binary. `source_id` is your own name for the
file, copied into the result as given. Make one reader and keep it: a reader
holds no state between reads and is safe to share between threads. Its
settings cannot be changed once built; for other settings, build another.

What comes back is a `FileResult`. Its JSON has these parts:

- `source`: your `id` for the file, its `sha256`, `size`, `media_type` and
  number of `pages`.
- `setup`: the library version, the specialty, the model of each role (`sort`,
  `read`, `verify`), the effort, `read_ssn`, and a `digest` of everything a
  request is built from. Two results with one digest were read by models of
  the same names, asked the same things. A model's own settings, such as an
  adapter's `max_tokens`, are not in it, nor are the checks a kind runs.
- `started_at` and `seconds`.
- `pages`: each page's size as drawn, the SHA-256 of its image, how far the
  sort said to turn it, whether the sort called it `blank`, and its `ink`:
  the share of the page, below a fax header line, that is much darker than
  its paper. A blank page is shown to no read, so its ink checks the sort's
  word (below).
- `documents`: each document found, in file order (below).
- `disposition`: what the whole file is, from the kinds of its documents.
  `spam`: there is at least one document and every one is `junk`.
  `unknown`: no document was found, or every one is `other`, or the file
  holds only `junk` and `other` with at least one `other`, or every one is
  `junk` but the file's `needs_review` holds `page_fits_no_document` or
  `blank_page_has_marks`, which say a page was placed in no document and so
  was not seen as junk. `mixed`: a `junk`
  or `other` document sits beside a document of another kind. `documents`:
  no document is `junk` or `other`. The word rests on the sort alone: one
  model's word, checked by no second read. If you throw `spam` away unseen,
  you trust the sort that far.
- `needs_review`: reasons about the file as a whole.
- `steps`: every request sent to a model: its number, `action` (`sort`,
  `read` or `verify`), `model`, `document`, `pages`, `outcome` (`answered`,
  `declined`, `cut_short` or `failed`), tokens, when it `started` (seconds
  from the start of the read) and how many `seconds` it took, and the
  endpoint's `request_id`, which a failed request keeps too. One step can
  stand for several tries: the SDK and the adapter retry inside it (see
  "Errors").
- `usage`: the totals of the steps.

`medstruct schema result` prints the JSON schema of the whole result, with a
description of every field.

## The result, explained

### A document

Each document has a `kind`, its `pages`, a `title` and `summary`, its `data`,
its `fields`, its `needs_review`, the `steps` that read it, `verified_by`, and
a `confidence`. `verified_by` lists the steps of the verifying reads whose
answers were compared with the first read: one that failed, declined, was cut
short or gave no answer that fits is not among them.

`data` holds the values, in the kind's format (`medstruct schema KIND`). It is
null for a kind that is sorted but not read, and when the read failed, and
then a reason says why. A whole number arrives as a JSON number and a decimal
one as a string (`"1.5"`). Dates are stored as `YYYY-MM-DD`. Nothing is
worked out from other values: no total from a rate, no end date from a
start, no blank filled in.

### A field

`fields` says how each value was read, by its path. List items count from 1:
`services.2.code` is the code on the second service line. Each entry gives:

- `page`: the page the value is on, as the model gave it.
- `handwritten`: whether it was written by hand.
- `confidence`: one of four (below).
- `printed`: the text as printed, when the stored value is written another way
  (a date stored `2026-12-01` was printed `12/01/2026`; a fee stored
  `1150.00` was printed `$1,150.00`, its currency sign set aside), or could
  not be read as the field's type.
- `other_reads`: each verifying read that did not give the stored value, with
  the `step` that made it, its `status` (`read`, `blank` or `illegible`) and
  its `value`.

A blank field is null in `data` and has an entry in `fields` only when it is in
doubt. An object inside the data, such as `member`, is null when no field in it
has a value, for every built-in kind. A kind of your own that defaults an
object to an object of blanks gets that object instead. A list is as long as the highest item number the read gave.

A field's confidence:

- `confirmed`: a critical field, with a value, that every verifying read that
  answered read the same way, and that no reason names. Only critical fields
  are read again.
- `single`: the value comes from the first read alone, and no reason names it.
- `doubtful`: a reason names the field or its list.
- `illegible`: the field is on the page and no read could make it out. The
  document carries `cannot_be_read` for it, critical when the field is.

A document's confidence: `unread` when `data` is null; `doubtful` when
`needs_review` is not empty; `confirmed` when nothing is in doubt and at least
one verifying read counted (`verified_by` is not empty); `single` when nothing
is in doubt but none counted.

### Reasons

Each reason has a `code`, a short name that stays the same from release to
release, a `field` (or null), the `reason` in plain words, and `critical`. A
program acts on the code; the sentence is for a person. A reason on a field is
critical when the field is.

The reasons a document can carry:

| Code | Reason | What it means |
|---|---|---|
| `reads_disagree` | the reads disagree | A verifying read of a critical field found another value, or none where the first read found one. |
| `item_counts_differ` | the reads found a different number of items | A verifying read counted a list differently from the first read. |
| `not_reported` | a read did not report it | A read gave no entry for a critical field, or no count for a list that holds one. Every read is asked for both, blank or not, so a read that leaves one out has not said it looked, and its silence confirms nothing. This holds for the first read with no verifying read too. |
| `verify_failed` | a verifying read failed | A verifying read gave no usable answer; the others still count. Never critical. |
| `model_unsure` | the model is unsure | A model said it was not sure of the value. |
| `read_twice` | read twice in one answer with different values | The model gave the field twice, differently. |
| `century_in_doubt` | a two-digit year could be another century | The year was placed 80 or more years back. |
| `not_converted` | could not be read as a date (or number, or choice) | The text does not fit the field's type. `printed` holds it. |
| `cannot_be_read` | cannot be read | The field is on the page but no read could make it out. Its confidence is `illegible`. |
| `page_not_shown` | its page is not one the read was shown | The model gave the field a page that was not among the document's pages sent to it. The page number stays as the model gave it. |
| `fits_no_field` | an entry in the reading fits no field | The model reported a field the request did not ask for. Never critical. |
| `count_and_items_differ` | the list's count and its items differ | The model's count of a list does not match its rows. |
| `empty_item` | an item of the list is empty | A row of a list has nothing in it. |
| `declined` | the model declined to read this document | A refusal. `data` is null. Never critical. |
| `unparsed` | the reading could not be parsed | Two answers in a row did not fit. `data` is null. Never critical. |
| `cut_short` | the model's answer was cut short | The answer hit the token cap. `data` is null. Never critical. |
| `pages_unread` | only the first N of M pages were read | The document was longer than one request holds. Never critical. |
| `no_format` | no format for this kind of document | The kind is `other`. Never critical. |
| `start_after_end` | start is after end | A period's start date falls after its end date. |
| `future_birth` | birth date is in the future | |
| `fails_npi_check` | fails the NPI check | The number's check digit is wrong. |
| `not_a_diagnosis_code` | does not have the form of a diagnosis code | Neither the ICD-10 nor the ICD-9 form. |
| `diagnosis_code_not_listed` | diagnosis code is not in the ICD-10-CM lists for fiscal years 2026 and 2027 or the ICD-9-CM list | The code has a diagnosis code's form but is not in the list of its system, among those that ship with the library. Dots and case are set aside. A misread that lands on another real code passes. |
| `code_not_listed` | billing code is not in the table for these dates | The code is not in the specialty's billing-code table on the service dates. Only a specialty with a table, such as `ABA`, checks codes. |
| `phone_not_ten_digits` | phone number does not have ten digits | |

The reasons on the file itself:

| Code | Reason |
|---|---|
| `page_fits_no_document` | page N fits no document |
| `never_started` | page N continues a document that never started |
| `blank_page_has_marks` | page N was called blank and was not read, but it has marks on it |
| `no_document` | the file holds no document |

`blank_page_has_marks` checks the sort without a model: a page it called
blank has more than 0.0005 of its body in ink. The body leaves out the top
and bottom 4% of the page, where a fax machine prints its header line, and a
pixel is ink when it is more than 64 grey levels darker than the paper. The
check cannot catch a page with fewer than about 25 printed characters, or
writing fainter than that, and it flags a speckled or bordered scan of an
empty page.

### Acting on a result

Start with the file: `result.needs_a_person()`. A reason on the file concerns
every document in it, since any of them may be missing a page, so it needs a
person under either rule. Otherwise the file needs a person when any of its
documents does.

Two rules for making a record without a person, on the file or one document:

- Strict: only when `needs_review` is empty. `needs_a_person()` applies it.
- Looser: only when `needs_review` holds no critical reason and no reason
  without a field. A reason without a field, such as a failed read, is never
  critical, so a rule that looks only at `critical` would let it through.
  `needs_a_person(strict=False)` applies it.

## Specialties

A specialty says who receives the files and which kinds of document to sort
them into. Two ship:

- `GENERAL`, the default: "a healthcare provider", eleven kinds, no
  billing-code table.
- `ABA`: "a provider of ABA therapy", the same kinds, and the ABA
  billing-code table, which checks each service code against its dates.

An ABA provider must pass `Reader(..., specialty=ABA)` or `--specialty aba`.

The eleven kinds are authorization, referral, face_sheet, clinical_note,
diagnostic_evaluation, insurance_card, records_request, payer_notice,
cover_sheet, junk and other. Fields are read for authorization, referral and
face_sheet; the rest get a kind, pages, a title and a summary. `junk` is a fax
nobody asked for, such as advertising, a sales offer, a scam, or a fax meant
for someone else's business.

## Adding a kind of document

Build a model of the fields on `Extracted`, describe each field with a
`FieldSpec`, wrap them in a `Kind`, and put the kind in a specialty of your
own, before `other`. All names and fields here are invented:

<!-- tested: adding-a-kind -->
```python
from pydantic import Field

from medstruct import GENERAL, Extracted, FieldSpec, Kind, Specialty
from medstruct.kinds import Date, Number, StartNotAfterEnd, Text


class Appliance(Extracted):
    code: Text = None
    fee: Number = None


class TreatmentPlan(Extracted):
    patient_name: Text = None
    plan_date: Date = None
    valid_until: Date = None
    appliances: list[Appliance] = Field(default_factory=list)


ORTHO_PLAN = Kind(
    "ortho_plan",
    "an orthodontist's treatment plan with the fee of each appliance.",
    TreatmentPlan,
    {
        "patient_name": FieldSpec("name", True, note="the patient's name."),
        "plan_date": FieldSpec("date", note="the date of the plan."),
        "valid_until": FieldSpec("date", note="the last date the plan's fees hold."),
        "appliances.code": FieldSpec("code", True, note="the procedure code of the line."),
        "appliances.fee": FieldSpec("number", note="the fee of the line."),
    },
    groups={"appliances": "one item per printed line of the fee table."},
    reading="An orthodontic treatment plan lists each planned appliance and its fee.",
    rules=(StartNotAfterEnd("plan_date", "valid_until"),),
)

ORTHO = Specialty(
    "ortho",
    "an orthodontic practice",
    (*GENERAL.kinds[:-1], ORTHO_PLAN, GENERAL.kind("other")),
)
```

`Reader(model, specialty=ORTHO)` now offers `ortho_plan` to the sort, reads
its fields, verifies the two critical ones, and flags a plan date after its
end. A `Kind` and a `Specialty` check themselves when built and raise
`ValueError` naming what is wrong.

- A field's type is one of text, name, id, code, date, number, phone, choice
  or ssn. Annotate a date `Date`, a number `Number`, a choice a `Literal` of
  its words `| None`, and anything else `Text`. Write a choice's words in
  lower case with underscores (`in_network`): a read is matched to them in
  that form, and a kind with a word written another way is refused.
- A model holds plain values, objects of plain values, and lists of such
  objects; nothing nests deeper. `groups` maps each list to what one item of
  it is, which the model is told.
- `critical=True` marks a field that must be right. Only critical fields are
  read again and can be `confirmed`.
- `note` is what the model is told the field holds. Changing it changes the
  instructions, and so the result's `setup.digest`.
- `check` names a check on the field's own value: `"npi"`, `"diagnosis_code"`
  or `"birth_date"`.
- A rule reads several fields. `StartNotAfterEnd`, `NpiWhenLabelled` and
  `CodeInTable` ship in `medstruct.kinds`; the docstring of `Rule`, there too,
  shows how to write one.
- `Specialty(..., code_table=CodeTable(...))` gives `CodeInTable` a table of
  billing codes with their dates (`medstruct.codes`).
- `medstruct.kinds.common` holds what the built-in kinds share: the models
  `Patient`, `Guardian`, `Coverage`, `Identifier` and `Diagnosis`, and their
  field lists (`patient_fields()`, `coverage_fields()` and so on). A kind of
  your own can reuse them.

Three traps. An object inside the data, such as `data.member`, is `None` when
no field in it has a value, for every built-in kind, so a rule must look at the
object before any field of it. A kind of your own that defaults an object to an
object of blanks gets that object, so a rule should handle both. And a rule that raises, or a validator on your model that refuses what
was read, fails the whole file with a `MedstructError` that names the kind.

On the command line, name a specialty of your own `module:NAME`: the dotted
module and the name the `Specialty` has in it. With the example above in
`ortho/kinds.py`, `medstruct read FILE --specialty ortho.kinds:ORTHO` reads
with it. `medstruct score`, `medstruct schema` and `tools/compare_setups.py`
take the same. Python must be able to import the module: install your
package, or set `PYTHONPATH` to the folder that holds it.

### Trying a kind without an endpoint

A model answers in JSON, in a schema the library passes with each request. A
sort answer says, for each page shown, how far to turn it, whether it is
blank, and which parts of which kinds are on it. A reading gives one entry per
field, with its `item` (0 outside a list, from 1 inside one), and a `count`
for each list. Every read is asked for an entry for each critical field, with
`"status": "blank"` and an empty value when the page has none.

A stand-in model that answers from these two is enough to try a kind. It tells
the sort from a read by the schema, and answers a verifying read, which asks
only for the critical fields, with the entries its schema allows:

<!-- tested: stand-in -->
```python
from medstruct import Reader
from medstruct.models import ModelAnswer

SORT = {"pages": [{"page": 1, "turn": 0, "blank": False, "parts": [
    {"kind": "ortho_plan", "starts_document": True, "title": "Treatment Plan", "summary": ""}]}]}
READING = {
    "fields": [
        {"path": path, "item": item, "value": value, "page": 1,
         "handwritten": False, "sure": True, "status": "read"}
        for path, item, value in [
            ("patient_name", 0, "Leo Varga"),
            ("plan_date", 0, "05/01/2027"),
            ("valid_until", 0, "04/01/2027"),
            ("appliances.code", 1, "D8080"),
            ("appliances.fee", 1, "$5,200.00"),
        ]
    ],
    "groups": [{"path": "appliances", "count": 1}],
}


class StandIn:
    name = "stand-in"

    def ask(self, *, instructions, pages, schema, effort):
        if "pages" in schema["properties"]:
            return ModelAnswer(SORT, declined=False, input_tokens=0, output_tokens=0)
        asked = schema["properties"]["fields"]["items"]["properties"]["path"]["enum"]
        fields = [entry for entry in READING["fields"] if entry["path"] in asked]
        answer = {"fields": fields, "groups": READING["groups"]}
        return ModelAnswer(answer, declined=False, input_tokens=0, output_tokens=0)


# Any file of one page will do: the stand-in never looks at it.
result = Reader(StandIn(), specialty=ORTHO).read("samples/invented/insurance-card.png")
```

The plan comes back `doubtful`, with `start_after_end` on `plan_date`; the
name and the code are `confirmed`, and the fee is stored `5200.00`. Both
examples run in `tests/test_readme_examples.py`.

## Choosing models

A read has three roles:

- **sort**: says what is on each page.
- **read**: reads every field of a document once.
- **verify**: each verifier reads the critical fields again, on its own,
  asked another way. A critical field is `confirmed` only when every verifier
  that answered agrees with the first read. There is no vote and no judge.

By default one model, Claude Opus 5.5, takes every role and verifies once.
Different models are less likely to make the same mistake than one model asked
twice.

```python
from medstruct import ABA, Reader
from medstruct.models import ClaudeOnBedrock
from medstruct.models.bedrock import HAIKU, OPUS, SONNET

opus = ClaudeOnBedrock(region="us-east-2", model=OPUS)
reader = Reader(
    opus,
    sort_model=ClaudeOnBedrock(region="us-east-2", model=HAIKU),
    verifiers=[opus, ClaudeOnBedrock(region="us-east-2", model=SONNET)],
    specialty=ABA,
)
```

To find the least expensive setup that is good enough, score several setups on
the same checked files (see "Measuring it on your own files" first):

```sh
OPUS=us.anthropic.claude-opus-5-5
SONNET=us.anthropic.claude-sonnet-5-5
HAIKU=us.anthropic.claude-haiku-5-5
uv run python tools/compare_setups.py FOLDER \
  opus:read=$OPUS \
  haiku-sorts:read=$OPUS,sort=$HAIKU \
  sonnet-reads:read=$SONNET,verify=$SONNET+$OPUS \
  --specialty aba --region us-east-2 --details DIR \
  --price $OPUS=4,20 --price $SONNET=2,10 --price $HAIKU=0.1,0.5
```

A setup is `name:read=ID[,sort=ID][,verify=ID+ID]`. Without `verify`, the
read model verifies once; `verify=` alone means no verifier. The tool prints,
for each setup, files that failed, silent errors, unflagged critical fields
with the most of them that may be wrong, the share of documents that need a
person, requests and tokens by model, and the cost when you give `--price` for
every model. Each setup after the first is compared with the first by an exact
McNemar test, by field and by document, and the tool says how many fields it
could not pair. It makes no correction for comparing several setups, and its
last line says so: the more setups you compare, the likelier that one seems to
differ by chance. Every setup reads every file, so it costs money.

Prices are yours to give. The Claude API reference, in its table cached on
2026-11-03, lists per million input and output tokens Opus 5.5 at $4 and $20,
Sonnet 5.5 at $2 and $10, and Haiku 5.5 at $0.10 and $0.50 for a prompt of up
to 100,000 tokens and $0.50 and $2.50 beyond. A request of 20 pages comes near
that line. Bedrock prices its models on its own.

## Behind a web service

One reader serves every request: build it once and share it. FastAPI runs a
plain `def` route in a thread pool, and the reader is safe to call from many
threads at once. FastAPI is not a dependency of Medstruct; install it in your
own project.

<!-- tested: fastapi -->
```python
import os

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import Response

from medstruct import ABA, MedstructError, Reader, TooManyPages, UnreadableFile
from medstruct.models import ClaudeOnBedrock

MAX_BYTES = 20_000_000
reader = Reader(ClaudeOnBedrock(region=os.environ["MEDSTRUCT_BEDROCK_REGION"]), specialty=ABA)
app = FastAPI()


@app.post("/read")
def read(file: UploadFile, source_id: str) -> Response:
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "the file is too large")
    try:
        result = reader.read(data, source_id=source_id)
    except (UnreadableFile, TooManyPages) as error:
        raise HTTPException(422, str(error)) from None
    except MedstructError as error:
        raise HTTPException(502, str(error)) from None
    return Response(result.to_json(), media_type="application/json")
```

`tests/test_readme_examples.py` runs this code against a scripted model when
FastAPI is installed:
`uv run --with fastapi --with httpx --with python-multipart python -m pytest tests/test_readme_examples.py`.
(Call pytest through `python -m`: the bare `pytest` command runs in the
project's own environment, which lacks FastAPI, and the test is skipped.)

The caller names each upload with its own ID, a query parameter
(`/read?source_id=...`), which the result carries. Never use the upload's file
name for it: a file name can hold a patient's name.

Mind these:

- **Size.** The check above runs after the upload has arrived. Set a limit
  on the request body in the server or proxy in front as well.
- **Temporary files.** Starlette, under FastAPI, writes an upload of more than
  1 MB to a temporary file while it parses the form. That file holds patient
  data. Keep the server's temporary folder on encrypted storage that only the
  service can read.
- **Time.** One read sends several requests and takes tens of seconds; a long
  file takes minutes. Set the server's and proxy's timeouts to several
  minutes, or queue the work and let the client fetch the result later.
- **Load.** Each read sends up to `max_parallel` requests at once (4 by
  default), and FastAPI runs up to 40 routes at once by default. Size both to
  your Bedrock quota.
- **Errors.** The messages of the library's errors hold no page content, so
  they may go back to the client. A `ModelError` loses the whole file.
- **What goes back.** The result is patient data; serve it only over an
  authenticated, encrypted connection.

## Settings

```python
Reader(
    model,
    sort_model=None,
    verifiers=None,
    specialty=GENERAL,
    read_ssn=True,
    max_pages=100,
    max_parallel=4,
)
```

| Setting | Command line | What it does |
|---|---|---|
| `model` | `--model ID` | The model of the first read, and of every role with no model of its own. |
| `sort_model` | `--sort-model ID` | Sort the pages with another model, such as a cheaper one. |
| `verifiers` | `--verifier ID`, once per verifier | The models that read the critical fields again. `None` means one verifying read by `model`. Each verifier adds one request for each document read. |
| `verifiers=[]` | `--no-verify` | Verify nothing. Then no field is `confirmed`. |
| `specialty` | `--specialty general\|aba\|module:NAME` | Who receives the files: the kinds and the billing-code table. |
| `read_ssn` | `--no-ssn` | With `False`, no request asks for a Social Security number. A number printed under another label, such as a member ID that is the SSN, can still land in that other field. |
| `max_pages` | none | A file of more pages raises `TooManyPages`; it is not cut. |
| `max_parallel` | `--max-parallel N` | Requests one read sends at once. |

`read` also takes `source_id`; on the command line, `--source-id ID`.

## The command line

```sh
medstruct read FILE --specialty aba            # print the file's result as JSON
medstruct schema authorization                 # print the format of a kind that is read
medstruct schema result                        # print the format of a whole result
medstruct score FOLDER --specialty aba         # score a folder against answer files
```

In the repository, put `uv run` before each. `read` and `score` need a
region: `--region` or `MEDSTRUCT_BEDROCK_REGION`. `--specialty` takes
`general`, `aba`, or `module:NAME` for a specialty of your own (see "Adding a
kind of document"). `schema` takes `result` or a kind the specialty reads; a
kind that is only sorted, such as `cover_sheet`, has no format, and naming it
is a usage error. In a kind's schema, the description of each critical field
ends "Critical: each verifier reads it again, and the reads are compared."
`medstruct COMMAND --help` lists every option. The command exits 1 on a
library error and prints one line with no page content, and 2 on a usage
error.

## Measuring it on your own files

The live runs so far say little about your files: measure on those.
`medstruct score` does it, and the files stay where they are.

1. Put the files in a folder: PDFs and images, named `NAME.pdf`,
   `NAME.png`, `NAME.tif` and so on.
2. Run `medstruct score FOLDER --specialty aba --draft`. For each file with
   neither an answer file nor a draft, it writes the reading as
   `NAME.draft.json`.
3. A person checks each draft against its file and corrects it. Where they
   cannot settle a field, they list it in the document's `"unsure"`: a path
   (`member.id`), a list item's field (`services.2.code`), or a list's name.
   An unsure field is not scored.
4. Rename the checked draft to `NAME.answers.json`. A draft is never scored.
5. Run `medstruct score FOLDER --specialty aba`. Add `--json` for one JSON
   object, and `--detail FILE` for one line per field.

For a reader the command line cannot build, such as one with a model of your
own, score from Python; `report.as_dict()` is what `--json` prints:

```python
from pathlib import Path

from medstruct.score import score_folder

report = score_folder(Reader(StandIn(), specialty=ORTHO), Path("checked"))
print(report.as_text())
```

The report pairs each document read with the answer it shares the most pages
with, and counts by field: `right`, `wrong`, `missed` (only the answer has a
value) and `made_up` (only the read has one). A value is right when it equals
the answer's in the form two reads are compared in: text without its case and
most of its punctuation, an ID or a code by its letters and digits, a phone
number by its digits, a date or a number by its value. Of the wrong, made-up
and missed, `flagged` counts those a reason points at, and `silent_errors`
those of a critical field that no reason points at. Then:

- **Need a person**: the documents found that have a reason of their own or
  are in a file with one, since a reason on a file concerns every document in
  it.
- **Files by disposition**: how many files scored the reader called `spam`,
  `unknown`, `mixed` and `documents`, and how many it called `spam` whose
  answers hold a document of a kind that is read. That is the costly error:
  a caller who throws spam away unseen loses that document.
- **Unflagged critical fields**: critical fields no reason points at: none on
  the field, its list, its whole document or its file. A person who works
  through every reason is never led to them. One is wrong when its value is
  wrong, made up or missed. So a critical value the reader left out with no
  reason counts, and so does every critical value of a document it never
  found. The wrong ones are the silent errors: the report gives how many, how
  many of each sort, and the bound by field.
- **Unflagged documents**: documents nobody is asked to look at. One is a
  document the reader found, of any kind, with no reason on it and none on
  its file. Another is a document of the answers that the reader never found,
  in a file with no reason. A document is wrong when the answers hold no
  document of its kind where it sits, when it was never found, or when a
  critical field of it is wrong, made up or missed. The report gives how many
  are wrong, with the bound by document. A document of a kind that is read,
  whose answer has `"data": null`, is left out: nobody checked its fields.
- A document the answers do not hold is scored too: every value in it counts
  as made up.
- By confidence: the values the reader gave, and how many were wrong, for
  `confirmed`, `single` and `doubtful`. One line follows for the values the
  answers hold that the reader gave none for, with how many of them a reason
  points at.
- By reason: the fields each code named and how many were wrong.
- Requests and tokens by action and model.

**The bound.** "At most 2.95% wrong, with 95% confidence" is the exact
Clopper-Pearson upper bound for what was counted: the highest error rate the
count leaves plausible. With no error it is about 3 divided by the count, so
100 with no error still allow up to 2.95%, and a claim below 0.1% needs about
3,000. Where nothing was counted there is no bound, and none is printed
(`null` in JSON). Fields of one document are not independent, so the true rate
by field may lie above its bound. The bound by document does not rest on that,
but it holds only for documents like the ones scored. Files of one sender or
one template are alike: they count for less than their number, and say nothing
of a sender or a template you did not score. So score files as varied as the
ones you will meet.

To decide whether to stop reviewing documents the reader did not flag, use the
bound by document. It counts every document nobody is asked to look at, and
calls one wrong for a missed value, for a wrong kind, and for never being
found. It rests on two things: the answers being right, and your scored
documents being like the ones the reader will meet.

When a file failed, the requests and tokens are marked "at least". The
requests its read had sent are counted when the error says them
(`ModelError.steps`), but a request that failed reports no tokens.

Answer files and drafts hold patient data: keep them private. The report and
the detail lines hold no value and no file name, so you can share them. A
file that fails is named on stderr, not in the report, and the run goes on.

## Limits

- Files: PDF, PNG, JPEG, TIFF (every frame a page), GIF, BMP and WebP,
  decided by content. At most 100 pages unless you raise `max_pages`. An
  image of more than 8 bits a channel, such as a 16-bit TIFF, is refused
  with `UnreadableFile`.
- A PDF form is drawn with the values typed into its fields. A dynamic XFA
  form, whose pages only an XFA viewer can lay out, is refused with
  `UnreadableFile`: its PDF holds a placeholder page. A form that has an XFA
  entry beside ordinary fields is drawn from its fields, and `pypdfium2` logs
  a warning that its PDFium has no XFA support. No script in a PDF runs: the
  PDFium that the locked `pypdfium2` installs has no script engine, and a
  test fails where one does.
- Pages are drawn in grey, to fit the model's limits: a long edge of at most
  2,576 pixels and at most 4,784 visual tokens. A US Letter page comes out
  1,688 by 2,184 pixels.
- One request holds at most 20 pages and 15,000,000 bytes of page images. A
  longer document is read from its first pages, and a reason says so.
- Fields for three kinds only, unless you add your own.
- Claude on Amazon Bedrock is the only model adapter. Another model fits
  through the `VisionModel` protocol in `medstruct.models`: a `name` and an
  `ask(instructions=, pages=, schema=, effort=)` that returns a `ModelAnswer`,
  puts `Page N:` before each page, reports a refusal as `declined` and an
  answer stopped at its cap as `cut_short`, raises a new `ModelError` for each request
  that fails (the library sets `.steps` on the error it receives, so one shared
  instance would be overwritten), logs nothing, and is safe to call from several threads.
- A declined sort, or a failed sort or first read, loses the whole file with
  a `ModelError`. A declined or cut-short read becomes a reason.
- The diagnosis-code lists cover ICD-10-CM fiscal years 2026 and 2027 and
  ICD-9-CM version 32. A newer code is flagged until the list is refreshed.

## Errors

Every error the library raises on purpose is a `MedstructError`:

- `UnreadableFile`: the file is not a PDF or an image the library can open
  and draw.
- `TooManyPages`: the file has more than `max_pages` pages.
- `ModelError`: a request failed after its retries, or the sort's answer could
  not be used. Its message names only the failure's class and, when the
  endpoint gave one, the status (also in `.status`). `.request_id` holds the
  endpoint's own ID for the request that failed, when it gave one. When
  `Reader.read` raises it, `.steps` holds every request the read had sent,
  numbered as a result's steps are, so a failed file still says what it cost.
- `LoggerAtDebug`: a logger that would write patient data at DEBUG is enabled
  for DEBUG, so an image file was not opened or a request was not sent. The
  message names the logger and says how to quiet it.
- `MedstructError` itself: a client with tracing on was passed in, a kind's
  model refused the data read, or a rule of a kind raised an error. The last
  two fail the whole file, and the message names the kind (and the rule's
  class), never what was read.

Before the answer starts, the SDK retries a request up to twice after a
connection error, a timeout or a status such as 429 or 500. `ClaudeOnBedrock`
then tries the whole request once more after a failure once the answer has
started, after a connection failure, and after a 403. `Reader.read` raises
`TypeError` for a `source_id` that is not a string, before it reads a page.

## The invented samples

`samples/invented/` holds ten PDF samples, an insurance card as a PNG, and one
sample as a two-page Group 4 TIFF, each with an answer file. Every person,
payer, practice and number in them is made up. They are clean typed pages.
`tools/make_invented_faxes.py` writes them, the same bytes on every run with
the Pillow version in `uv.lock`:

```sh
uv run python tools/make_invented_faxes.py --out samples/invented
```

It also writes worn copies of the PDF samples, tilted, specked and black and
white like a fax line leaves them, into a folder outside the repository:

```sh
uv run python tools/make_invented_faxes.py --worn /tmp/worn --seed 1
```

To change a sample, change the script and run it again.

## Working on it

- `uv run pytest` runs the tests; none calls a model endpoint. Every commit
  must pass them, `uv run ruff check` and `uv run ruff format --check`.
- The strict type check: `uv run --with mypy mypy --strict src/medstruct`.
