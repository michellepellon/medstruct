# How one field of a document is named, and the path its name comes from. It imports
# nothing, so the checks, the wire, the comparison, the reader and the score all use it.


def field_path(path: str, item: int) -> str:
    """The name of one field in a document: the item number goes after the list's name.

    `item` is 0 for a field outside any list, and counts from 1 inside a list:
    `field_path("lines.fee", 2)` is "lines.2.fee".
    """
    if item == 0:
        return path
    group, rest = path.split(".", 1)
    return f"{group}.{item}.{rest}"


def spec_path(name: str) -> str:
    """The path of a field's name, the key of its FieldSpec: a list item's number taken out.

    `spec_path("lines.2.fee")` is "lines.fee".
    """
    return ".".join(part for part in name.split(".") if not part.isdigit())
