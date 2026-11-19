# The face sheet kind: patient, guardians, guarantor and coverages from a registration.
# Holds its model, its field list with each field's note, and its lists.
from pydantic import Field

from medstruct.kinds.base import Extracted, FieldSpec, Kind, Text
from medstruct.kinds.common import (
    COVERAGE_DATES,
    COVERAGES_ITEM,
    GUARDIANS_ITEM,
    IDENTIFIERS_ITEM,
    PRIMARY_CARE_PROVIDER,
    Coverage,
    Guardian,
    Identifier,
    Patient,
    coverage_fields,
    guardian_fields,
    identifier_fields,
    patient_fields,
)


class Guarantor(Extracted):
    name: Text = None
    relationship: Text = None


class FaceSheet(Extracted):
    identifiers: list[Identifier] = Field(default_factory=list)
    patient: Patient | None = None
    guardians: list[Guardian] = Field(default_factory=list)
    guarantor: Guarantor | None = None
    coverages: list[Coverage] = Field(default_factory=list)
    primary_care_provider: Text = None


FIELDS = {
    **identifier_fields(value_critical=False),
    **patient_fields(),
    **guardian_fields(name_and_phones_critical=True),
    "guarantor.name": FieldSpec("name", note="the guarantor's name."),
    "guarantor.relationship": FieldSpec(
        "text", note="the guarantor's relationship to the patient, as printed."
    ),
    **coverage_fields(),
    "primary_care_provider": PRIMARY_CARE_PROVIDER,
}

FACE_SHEET = Kind(
    "face_sheet",
    "a patient summary page from a record system: the patient, contacts and guardians, "
    "guarantor, insurance coverages, primary care provider.",
    FaceSheet,
    FIELDS,
    {
        "identifiers": IDENTIFIERS_ITEM,
        "guardians": GUARDIANS_ITEM,
        "coverages": COVERAGES_ITEM,
    },
    reading=(
        "A face sheet is a patient summary page from a record system, with the patient, "
        "contacts and guardians, the guarantor and the coverages."
    ),
    rules=(COVERAGE_DATES,),
)
