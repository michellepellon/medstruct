# Checks the invented samples: ten PDFs, a card image and a TIFF; each loads and fits.
# Also checks the generator writes the same bytes on every run, worn copies included.
import json
import subprocess
import sys
from pathlib import Path

import pypdfium2
import pytest
from PIL import Image

from medstruct import ABA
from medstruct.pages import load_file

ROOT = Path(__file__).parent.parent
FOLDER = ROOT / "samples" / "invented"
SAMPLES = sorted(FOLDER.glob("*.pdf"))
IMAGE_SAMPLES = [FOLDER / "insurance-card.png", FOLDER / "auth-total-and-rate-tiff.tif"]
GENERATOR = ROOT / "tools" / "make_invented_faxes.py"


def generate(out: Path) -> None:
    subprocess.run([sys.executable, str(GENERATOR), "--out", str(out)], check=True)


def wear(out: Path, seed: int) -> None:
    command = [sys.executable, str(GENERATOR), "--worn", str(out), "--seed", str(seed)]
    subprocess.run(command, check=True)


def answers_of(path: Path) -> dict:
    return json.loads(path.with_suffix("").with_suffix(".answers.json").read_text())


def test_there_are_ten_invented_faxes_each_with_answers():
    assert len(SAMPLES) == 10
    assert all(path.with_suffix("").with_suffix(".answers.json").exists() for path in SAMPLES)


@pytest.mark.parametrize("path", SAMPLES + IMAGE_SAMPLES, ids=lambda p: p.name)
def test_every_sample_loads_and_its_answers_fit_the_kinds(path):
    pages = load_file(path).pages
    for document in answers_of(path)["documents"]:
        k = ABA.kind(document["kind"])
        assert all(1 <= n <= len(pages) for n in document["pages"])
        if k.model and document["data"] is not None:
            k.model.model_validate(document["data"])
        else:
            assert document["data"] is None


def test_the_generator_writes_the_same_bytes_twice(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    for out in (first, second):
        generate(out)
    assert {p.name: p.read_bytes() for p in first.iterdir()} == {
        p.name: p.read_bytes() for p in second.iterdir()
    }


def test_the_insurance_card_is_one_png_page_holding_one_card():
    loaded = load_file(FOLDER / "insurance-card.png")
    assert (loaded.media_type, len(loaded.pages)) == ("image/png", 1)
    assert answers_of(FOLDER / "insurance-card.png") == {
        "documents": [{"kind": "insurance_card", "pages": [1], "data": None}]
    }


def test_the_tiff_is_two_bilevel_group_4_pages_with_the_answers_of_its_pdf():
    path = FOLDER / "auth-total-and-rate-tiff.tif"
    with Image.open(path) as image:
        assert (image.n_frames, image.mode, image.info["compression"]) == (2, "1", "group4")
    loaded = load_file(path)
    assert (loaded.media_type, len(loaded.pages)) == ("image/tiff", 2)
    assert answers_of(path) == answers_of(FOLDER / "auth-total-and-rate.pdf")


def test_the_prose_approval_shares_its_first_page():
    answers = json.loads((SAMPLES[0].parent / "auth-prose-approval.answers.json").read_text())
    assert [(d["kind"], d["pages"]) for d in answers["documents"]] == [
        ("cover_sheet", [1]),
        ("authorization", [1, 2, 3]),
    ]


def test_the_committed_samples_are_what_the_generator_writes(tmp_path):
    generate(tmp_path)
    written = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    committed = {
        p.name: p.read_bytes()
        for p in (ROOT / "samples" / "invented").iterdir()
        if p.name.endswith((".pdf", ".png", ".tif", ".answers.json"))
    }
    stale = sorted(
        name
        for name in written.keys() | committed.keys()
        if written.get(name) != committed.get(name)
    )
    assert not stale, (
        f"these samples differ from what the generator writes: {stale}. Run "
        "`uv run python tools/make_invented_faxes.py --out samples/invented` and commit the "
        "result; never edit a sample by hand."
    )


def test_worn_copies_follow_their_seed_and_every_one_loads(tmp_path):
    first, again, other = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    wear(first, 1)
    wear(again, 1)
    wear(other, 2)
    worn = {p.name: p.read_bytes() for p in first.iterdir()}
    assert worn == {p.name: p.read_bytes() for p in again.iterdir()}
    pdfs = sorted(name for name in worn if name.endswith(".pdf"))
    assert pdfs == [path.name for path in SAMPLES]
    assert all(worn[name] != (other / name).read_bytes() for name in pdfs)
    for name in pdfs:
        assert worn[name] != (FOLDER / name).read_bytes()
        assert len(load_file(first / name).pages) == len(load_file(FOLDER / name).pages)
        answers = name.removesuffix(".pdf") + ".answers.json"
        assert worn[answers] == (FOLDER / answers).read_bytes()


def test_every_worn_page_is_black_and_white(tmp_path):
    # The page images held in the PDFs, before any drawing or resizing blends their edges.
    wear(tmp_path, 1)
    for path in sorted(tmp_path.glob("*.pdf")):
        document = pypdfium2.PdfDocument(path)
        try:
            for page in document:
                (picture,) = page.get_objects()
                image = picture.get_bitmap().to_pil().convert("L")
                assert set(image.tobytes()) == {0, 255}, path.name
        finally:
            document.close()


def test_worn_copies_are_not_written_where_git_would_keep_them():
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--worn", str(FOLDER / "worn")],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 2
    assert "--worn must name a folder outside the repository or one git ignores" in result.stderr
    assert not (FOLDER / "worn").exists()
