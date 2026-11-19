# Tests for specialties: the setting, the kinds and the code table a reader works with,
# the two built in, and the checks a specialty makes on itself when built.
import pytest

import medstruct
from medstruct import ABA, GENERAL, Extracted, FieldSpec, Kind, Specialty
from medstruct.codes import ABA_CODES

OTHER = GENERAL.kind("other")
MEMO = Kind("memo", "an invented memo.")


def test_the_general_specialty_serves_any_healthcare_provider():
    assert (GENERAL.name, GENERAL.setting) == ("general", "a healthcare provider")
    assert len(GENERAL.kinds) == 11


def test_the_aba_specialty_has_the_same_kinds_in_its_own_setting():
    assert (ABA.name, ABA.setting) == ("aba", "a provider of ABA therapy")
    assert ABA.kinds == GENERAL.kinds


def test_only_the_aba_specialty_has_a_table_of_billing_codes():
    assert ABA.code_table is ABA_CODES and GENERAL.code_table is None


def test_a_specialty_finds_its_kinds_by_name():
    assert GENERAL.kind("referral").name == "referral"
    with pytest.raises(KeyError):
        GENERAL.kind("menu")
    assert Specialty("clinic", "an invented clinic", (MEMO, OTHER)).kind("memo") is MEMO


def test_kind_names_in_a_specialty_are_unique():
    with pytest.raises(ValueError, match="memo"):
        Specialty("clinic", "an invented clinic", (MEMO, MEMO, OTHER))


def test_a_specialty_needs_a_kind_named_other_without_a_model():
    with pytest.raises(ValueError, match="other"):
        Specialty("clinic", "an invented clinic", (MEMO,))

    class _Note(Extracted):
        text: str | None = None

    read_other = Kind(
        "other",
        "a document that fits none of the kinds above.",
        _Note,
        {"text": FieldSpec("text", note="the text.")},
        {},
        reading="Read it.",
    )
    with pytest.raises(ValueError, match="other"):
        Specialty("clinic", "an invented clinic", (MEMO, read_other))


def test_a_specialty_holds_its_kinds_as_a_tuple():
    clinic = Specialty("clinic", "an invented clinic", [MEMO, OTHER])
    assert clinic.kinds == (MEMO, OTHER)


def test_the_package_exports_what_an_adopter_builds_with():
    for name in ("Specialty", "GENERAL", "ABA", "Kind", "FieldSpec", "Extracted"):
        assert name in medstruct.__all__ and hasattr(medstruct, name)


def test_other_is_the_last_kind_since_it_fits_none_of_the_kinds_above():
    with pytest.raises(ValueError, match="clinic.*other.*last"):
        Specialty("clinic", "an invented clinic", (OTHER, MEMO))


@pytest.mark.parametrize(("name", "setting"), [("", "an invented clinic"), ("clinic", " ")])
def test_a_specialty_needs_a_name_and_a_setting(name, setting):
    with pytest.raises(ValueError, match="name|setting"):
        Specialty(name, setting, (MEMO, OTHER))
