# Builds invented sort answers for tests: what the model says is on each page.
# The reader tests share this; every title and summary is empty.


def sort_of(*pages):
    """A sort answer. pages: one list of (kind, starts_document) pairs per page; a page with
    none is blank."""
    return {
        "pages": [
            {
                "page": n,
                "turn": 0,
                "blank": not parts,
                "parts": [
                    {"kind": k, "starts_document": s, "title": "", "summary": ""} for k, s in parts
                ],
            }
            for n, parts in enumerate(pages, start=1)
        ]
    }
