# Builds invented file results for tests that need a FileResult but no read.
# The source, setup and pages are made up; only documents and usage vary.
from datetime import UTC, datetime

from medstruct.reader import disposition_of
from medstruct.result import FileResult, Models, PageInfo, Setup, Source, Usage


def file_result(documents, *, pages=3, needs_review=(), usage=None, source_id=None):
    """A FileResult of these documents, with an invented source and setup, and the
    disposition the reader would give them."""
    documents = list(documents)
    needs_review = list(needs_review)
    return FileResult(
        source=Source(
            id=source_id, sha256="0" * 64, size=1000, media_type="application/pdf", pages=pages
        ),
        setup=Setup(
            library="0+invented",
            specialty="general",
            models=Models(sort="invented", read="invented", verify=["invented"]),
            effort="high",
            read_ssn=True,
            digest="1" * 64,
        ),
        started_at=datetime(2026, 11, 16, 9, 0, tzinfo=UTC),
        seconds=1.5,
        pages=[
            PageInfo(
                number=n, width=850, height=1100, sha256="2" * 64, turn=0, blank=False, ink=0.01
            )
            for n in range(1, pages + 1)
        ],
        documents=documents,
        disposition=disposition_of(
            [document.kind for document in documents], [reason.code for reason in needs_review]
        ),
        needs_review=needs_review,
        steps=[],
        usage=usage or Usage(),
    )
