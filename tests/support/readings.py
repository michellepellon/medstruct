# Builds invented wire entries and readings for tests, and completes a scripted reading
# as a model that follows the instructions would: a blank entry for every critical field.
from medstruct.kinds import Kind, critical_paths
from medstruct.wire import Entry, GroupCount, Reading


def entry(path, item, value, page=1, *, sure=True, status="read", handwritten=False):
    return Entry(
        path=path,
        item=item,
        value=value,
        page=page,
        handwritten=handwritten,
        sure=sure,
        status=status,
    )


def reading(*entries, groups=()):
    return Reading(entries=list(entries), groups=[GroupCount(path=p, count=c) for p, c in groups])


def complete(kind: Kind, answer, *, page: int | None = None):
    """A scripted reading as a stand-in that follows the instructions gives it.

    The instructions ask every read for an entry for every critical field, blank or not, for
    the document and for each item of a list, and for a count of every list. So this adds a
    blank entry wherever the answer has none for a critical field, and a count, the highest
    item number the answer uses, for each list that holds a critical field and has none. A
    blank entry goes on `page`, by default the page of the answer's first entry, or 1.

    `answer` is a reading as a model gives it, a dict of "fields" and "groups", or a Reading;
    what comes back is of the same sort, and the answer given is left as it was.
    """
    if isinstance(answer, Reading):
        return Reading.model_validate(complete(kind, answer.model_dump(by_alias=True), page=page))
    entries, counts = list(answer["fields"]), list(answer["groups"])
    if page is None:
        page = entries[0]["page"] if entries else 1
    reported = {(one["path"], one["item"]) for one in entries}
    counted = {one["path"]: one["count"] for one in counts}
    for path in critical_paths(kind):
        group = path.split(".")[0]
        if group not in kind.groups:
            items = [0]
        else:
            if group not in counted:
                used = [one["item"] for one in entries if one["path"].startswith(f"{group}.")]
                counted[group] = max(used, default=0)
                counts.append({"path": group, "count": counted[group]})
            items = range(1, counted[group] + 1)
        for item in items:
            if (path, item) not in reported:
                entries.append(
                    {
                        "path": path,
                        "item": item,
                        "value": "",
                        "page": page,
                        "handwritten": False,
                        "sure": True,
                        "status": "blank",
                    }
                )
    return {"fields": entries, "groups": counts}
