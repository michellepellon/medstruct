# The referral kind: an order or request that sends a patient for a service.
from pydantic import Field

from medstruct.checks import StartNotAfterEnd
from medstruct.kinds.base import Date, Extracted, FieldSpec, Kind, Number, Text
from medstruct.kinds.common import (
    COVERAGE_DATES,
    COVERAGES_ITEM,
    DIAGNOSES_ITEM,
    GUARDIANS_ITEM,
    IDENTIFIERS_ITEM,
    PRIMARY_CARE_PROVIDER,
    Coverage,
    Diagnosis,
    Guardian,
    Identifier,
    Patient,
    YesNo,
    coverage_fields,
    diagnosis_fields,
    guardian_fields,
    identifier_fields,
    patient_fields,
    yes_no,
)


class Assessment(Extracted):
    tool: Text = None
    score: Text = None
    date: Date = None


class ReferringProvider(Extracted):
    name: Text = None
    credentials: Text = None
    practice: Text = None
    address: Text = None
    npi: Text = None
    phone: Text = None
    fax: Text = None


class Referral(Extracted):
    service_requested: Text = None
    referred_to: Text = None
    reason: Text = None
    priority: Text = None
    status: Text = None
    referral_class: Text = None
    order_date: Date = None
    valid_from: Date = None
    valid_to: Date = None
    quantity_requested: Number = None
    quantity_authorized: Number = None
    signed: YesNo | None = None
    identifiers: list[Identifier] = Field(default_factory=list)
    patient: Patient | None = None
    guardians: list[Guardian] = Field(default_factory=list)
    coverages: list[Coverage] = Field(default_factory=list)
    diagnoses: list[Diagnosis] = Field(default_factory=list)
    assessments: list[Assessment] = Field(default_factory=list)
    referring_provider: ReferringProvider | None = None
    primary_care_provider: Text = None


FIELDS = {
    "service_requested": FieldSpec(
        "text", True, note="the service or procedure the order asks for."
    ),
    "referred_to": FieldSpec("text", note="who or where the patient is sent."),
    "reason": FieldSpec("text", note="the reason for the referral, as printed."),
    "priority": FieldSpec("text", note="the priority, as printed."),
    "status": FieldSpec(
        "text",
        note=(
            "the order's status word, as printed. That word is this field's value, never the "
            "entry's status."
        ),
    ),
    "referral_class": FieldSpec("text", note="the order's class, as printed."),
    "order_date": FieldSpec("date", True, note="the date of the order."),
    "valid_from": FieldSpec("date", note="the date the order is valid from."),
    "valid_to": FieldSpec("date", note="the date the order expires."),
    "quantity_requested": FieldSpec("number", note="the visits or quantity requested."),
    "quantity_authorized": FieldSpec("number", note="the visits or quantity authorized."),
    "signed": yes_no(
        "yes when the page shows a signature or the words Electronically signed by; no when "
        "it says the order is unsigned; blank otherwise."
    ),
    **identifier_fields(value_critical=False),
    **patient_fields(),
    **guardian_fields(name_and_phones_critical=False),
    **coverage_fields(),
    **diagnosis_fields(),
    "assessments.tool": FieldSpec("text", note="the assessment or screening tool's name."),
    "assessments.score": FieldSpec("text", note="its score or result, as printed."),
    "assessments.date": FieldSpec("date", note="the date it was given."),
    "referring_provider.name": FieldSpec(
        "name",
        True,
        note=(
            "the provider's name as printed, with a title before it (Dr. A. Chen), without "
            "the credentials that follow it."
        ),
    ),
    "referring_provider.credentials": FieldSpec(
        "text", note="credentials printed after the name (MD, NP)."
    ),
    "referring_provider.practice": FieldSpec("text", note="the provider's practice."),
    "referring_provider.address": FieldSpec("text", note="the provider's address."),
    "referring_provider.npi": FieldSpec(
        "id", note="the provider's number, only when the page labels it NPI.", check="npi"
    ),
    "referring_provider.phone": FieldSpec("phone", note="the provider's phone number."),
    "referring_provider.fax": FieldSpec("phone", note="the provider's fax number."),
    "primary_care_provider": PRIMARY_CARE_PROVIDER,
}

REFERRAL = Kind(
    "referral",
    "an order or request that sends a patient for a service, often a printout from a record "
    "system. A referral for any service counts, whatever the provider who receives it offers.",
    Referral,
    FIELDS,
    {
        "identifiers": IDENTIFIERS_ITEM,
        "guardians": GUARDIANS_ITEM,
        "coverages": COVERAGES_ITEM,
        "diagnoses": DIAGNOSES_ITEM,
        "assessments": "one item per assessment or screening tool printed with its result.",
    },
    reading=(
        "A referral is an order or request that sends a patient for a service, often a "
        "printout from a record system."
    ),
    rules=(StartNotAfterEnd("valid_from", "valid_to"), COVERAGE_DATES),
)
