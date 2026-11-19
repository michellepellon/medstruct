# Tests for the JSON schema of a kind's format: every field and list carries its
# note as a description, nested objects are inlined, and every object stays closed.
import json

import pytest

from medstruct import GENERAL
from medstruct.kinds import CRITICAL_SENTENCE, json_schema

kind = GENERAL.kind
THREE = [k.name for k in GENERAL.kinds if k.model is not None]


def _object_of(prop):
    """The object schema a property holds, directly, optionally or as list items; or None."""
    for option in [prop, prop.get("items", {}), *prop.get("anyOf", [])]:
        if option.get("type") == "object":
            return option
    return None


def _walk(schema, prefix=""):
    """Every leaf of a schema as (path, property schema), and every list as (name, schema)."""
    leaves, lists = [], []
    for name, prop in schema["properties"].items():
        if prop.get("type") == "array":
            lists.append((name, prop))
        inner = _object_of(prop)
        if inner is None:
            leaves.append((f"{prefix}{name}", prop))
        else:
            found_leaves, _ = _walk(inner, f"{prefix}{name}.")
            leaves += found_leaves
    return leaves, lists


def _objects(node):
    """Every object schema anywhere inside a schema."""
    found = []
    if isinstance(node, dict):
        if node.get("type") == "object":
            found.append(node)
        for value in node.values():
            found += _objects(value)
    elif isinstance(node, list):
        for value in node:
            found += _objects(value)
    return found


@pytest.mark.parametrize("name", THREE)
def test_every_leaf_of_the_kind_has_a_description(name):
    leaves, _ = _walk(json_schema(kind(name)))
    assert {path for path, _ in leaves} == set(kind(name).fields)
    assert [path for path, prop in leaves if not prop.get("description")] == []


@pytest.mark.parametrize("name", THREE)
def test_every_list_has_a_description_of_one_item(name):
    _, lists = _walk(json_schema(kind(name)))
    assert {group for group, _ in lists} == set(kind(name).groups)
    for group, prop in lists:
        assert prop["description"][1:] == kind(name).groups[group][1:]


@pytest.mark.parametrize("name", THREE)
def test_a_description_is_the_note_and_says_when_the_field_is_critical(name):
    k = kind(name)
    leaves, _ = _walk(json_schema(k))
    for path, prop in leaves:
        spec = k.fields[path]
        description = prop["description"]
        assert description[0].isupper(), path
        assert description[1:].startswith(spec.note[1:]), path
        assert description.endswith(CRITICAL_SENTENCE) == spec.critical, path


def test_two_paths_that_share_a_class_carry_their_own_descriptions():
    leaves = dict(_walk(json_schema(kind("authorization")))[0])
    requesting = leaves["requesting_provider.name"]["description"]
    servicing = leaves["servicing_provider.name"]["description"]
    assert requesting != servicing
    assert "with no role" in servicing and "with no role" not in requesting


def test_a_field_critical_in_one_kind_only_says_so_in_that_kind():
    authorization = dict(_walk(json_schema(kind("authorization")))[0])
    referral = dict(_walk(json_schema(kind("referral")))[0])
    assert authorization["identifiers.value"]["description"].endswith(CRITICAL_SENTENCE)
    assert not referral["identifiers.value"]["description"].endswith(CRITICAL_SENTENCE)


@pytest.mark.parametrize("name", THREE)
def test_nested_objects_are_inlined_and_every_object_is_closed(name):
    schema = json_schema(kind(name))
    text = json.dumps(schema)
    assert "$defs" not in text and "$ref" not in text
    objects = _objects(schema)
    assert len(objects) > 1
    assert all(obj.get("additionalProperties") is False for obj in objects)


@pytest.mark.parametrize("name", THREE)
def test_the_schema_keeps_the_models_types(name):
    schema = json_schema(kind(name))
    plain = kind(name).model.model_json_schema()
    assert schema["title"] == plain["title"] and schema["type"] == "object"
    assert list(schema["properties"]) == list(plain["properties"])


def test_each_call_builds_a_fresh_schema():
    first = json_schema(kind("referral"))
    first["properties"].clear()
    assert json_schema(kind("referral"))["properties"]


def test_a_kind_without_a_model_has_no_schema():
    with pytest.raises(ValueError, match="cover_sheet is sorted but not read, so it has no schema"):
        json_schema(kind("cover_sheet"))


def test_a_quantity_shows_the_forms_a_result_emits():
    leaves = dict(_walk(json_schema(kind("authorization")))[0])
    forms = [option["type"] for option in leaves["total.quantity"]["anyOf"]]
    # A whole quantity comes out as a number, any other as a string, so "number" never shows.
    assert forms == ["integer", "string", "null"]
    emitted = kind("authorization").model.model_validate(
        {"total": {"quantity": "1.5"}, "services": [{"approved_quantity": 2}]}
    )
    dumped = emitted.model_dump(mode="json")
    assert dumped["total"]["quantity"] == "1.5"
    assert dumped["services"][0]["approved_quantity"] == 2


def test_a_date_and_a_choice_keep_their_forms():
    leaves = dict(_walk(json_schema(kind("authorization")))[0])
    assert {"type": "string", "format": "date"} in leaves["notice_date"]["anyOf"]
    choice = leaves["decision"]["anyOf"][0]
    assert choice["type"] == "string" and "approved" in choice["enum"]
