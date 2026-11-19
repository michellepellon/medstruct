# The JSON schema of a kind's format, with each field's note and each list's note
# as its description, nested objects written out in place so each path has its own.
import copy
from typing import Any

from medstruct.kinds.base import Kind

# True of a reader with no verifier, with one and with several.
CRITICAL_SENTENCE = "Critical: each verifier reads it again, and the reads are compared."


def _inline(node: Any, defs: dict[str, Any]) -> Any:
    """The node with every $ref replaced by its own copy of the definition it points to."""
    if isinstance(node, list):
        return [_inline(value, defs) for value in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        target = defs[node["$ref"].removeprefix("#/$defs/")]
        # A nested model must not refer to itself, or this never ends.
        return _inline(copy.deepcopy(target), defs)
    return {key: _inline(value, defs) for key, value in node.items()}


def _object_in(prop: dict[str, Any]) -> dict[str, Any]:
    """The object schema a property holds, directly, optionally or as list items."""
    options: list[dict[str, Any]] = [prop, prop.get("items", {}), *prop.get("anyOf", [])]
    # A kind checks when built that each path's parent is an object or a list of objects.
    return next(option for option in options if option.get("type") == "object")


def _sentence(note: str) -> str:
    return note[:1].upper() + note[1:]


def json_schema(kind: Kind) -> dict[str, Any]:
    """The JSON schema of a kind's format as a result emits it, as `medstruct schema` prints it.

    Every leaf field has a description: its note, ending with the critical sentence when the
    field is critical. Every list has a description: what one item of it is. Nested objects
    are written out in place and there is no `$defs`, because one model class can sit at two
    paths with different notes. Every object keeps `additionalProperties: false`.

    Raises:
        ValueError: the kind is sorted but not read, so it has no model and no schema.
    """
    if kind.model is None:
        raise ValueError(f"{kind.name} is sorted but not read, so it has no schema")
    # The schema of what a result emits: a decimal quantity comes out as a string.
    plain = kind.model.model_json_schema(mode="serialization")
    defs = plain.pop("$defs", {})
    schema: dict[str, Any] = _inline(plain, defs)
    for group, note in kind.groups.items():
        schema["properties"][group]["description"] = _sentence(note)
    for path, spec in kind.fields.items():
        *parents, leaf = path.split(".")
        holder = schema
        for parent in parents:
            holder = _object_in(holder["properties"][parent])
        description = _sentence(spec.note)
        if spec.critical:
            description += f" {CRITICAL_SENTENCE}"
        holder["properties"][leaf]["description"] = description
    return schema
