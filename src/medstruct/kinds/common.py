# Models, field lists and notes that more than one kind uses: the patient, guardians,
# coverages, the identifier and diagnosis lists, and the yes/no choice.
from typing import Literal

from medstruct.checks import StartNotAfterEnd
from medstruct.kinds.base import Date, Extracted, FieldSpec, Text

YesNo = Literal["yes", "no"]


def yes_no(note: str) -> FieldSpec:
    """A field that holds yes or no."""
    return FieldSpec("choice", note=note)


# What one item of each shared list is.
IDENTIFIERS_ITEM = (
    "one item per document number printed for the document as a whole: an authorization "
    "number, reference number, case ID, file number, order number or referral number. The "
    "same number printed under two labels is two items. These are not identifiers: a "
    "member ID, a provider number, a patient record number, a phone or fax number, and a "
    "reference number printed on one service line."
)
DIAGNOSES_ITEM = (
    "one item per diagnosis code. When the page prints an ICD-10 code and an ICD-9 code "
    "side by side for one diagnosis, each code is its own item."
)
GUARDIANS_ITEM = "one item per person in the page's guardian, contact or emergency-contact list."
COVERAGES_ITEM = "one item per coverage block, in page order."

# Coverage dates are in order in every kind that has coverages.
COVERAGE_DATES = StartNotAfterEnd("coverages.effective_from", "coverages.effective_to")

# A field that a referral and a face sheet share outside any list.
PRIMARY_CARE_PROVIDER = FieldSpec("name", note="the primary care provider's name.")

_PHONES = (
    "every phone number printed for this person, with the labels printed beside them, in one "
    "text (Home: 303-555-0101 Mobile: 303-555-0102)."
)


class Identifier(Extracted):
    label: Text = None
    value: Text = None


class Diagnosis(Extracted):
    code: Text = None
    system: Text = None
    description: Text = None


class Patient(Extracted):
    first_name: Text = None
    last_name: Text = None
    legal_name: Text = None
    birth_date: Date = None
    sex: Text = None
    language: Text = None
    interpreter_needed: YesNo | None = None
    record_number: Text = None
    address: Text = None
    email: Text = None
    phones: Text = None


class Guardian(Extracted):
    name: Text = None
    relationship: Text = None
    legal_guardian: YesNo | None = None
    email: Text = None
    address: Text = None
    phones: Text = None


class Coverage(Extracted):
    level: Text = None
    payer: Text = None
    plan: Text = None
    member_id: Text = None
    group: Text = None
    relationship: Text = None
    subscriber_name: Text = None
    subscriber_birth_date: Date = None
    subscriber_ssn: Text = None
    effective_from: Date = None
    effective_to: Date = None


def identifier_fields(value_critical: bool) -> dict[str, FieldSpec]:
    return {
        "identifiers.label": FieldSpec(
            "text",
            note="the number's printed label, without the colon (Auth #, Reference#, Case ID).",
        ),
        "identifiers.value": FieldSpec("id", value_critical, note="the number."),
    }


def diagnosis_fields() -> dict[str, FieldSpec]:
    return {
        "diagnoses.code": FieldSpec("code", note="the diagnosis code.", check="diagnosis_code"),
        "diagnoses.system": FieldSpec(
            "text",
            note="the code system when the page names it (ICD-10-CM, ICD-9-CM); blank otherwise.",
        ),
        "diagnoses.description": FieldSpec("text", note="the diagnosis as described on the page."),
    }


def patient_fields() -> dict[str, FieldSpec]:
    return {
        "patient.first_name": FieldSpec(
            "name",
            True,
            note=(
                "the given name as printed, with a middle name or initial when one is printed. "
                "A name printed ORTIZ, MAYA gives MAYA here."
            ),
        ),
        "patient.last_name": FieldSpec(
            "name",
            True,
            note="the family name as printed. A name printed ORTIZ, MAYA gives ORTIZ here.",
        ),
        "patient.legal_name": FieldSpec(
            "name", note="a legal name, only when the page prints one of its own."
        ),
        "patient.birth_date": FieldSpec(
            "date", True, note="the patient's date of birth.", check="birth_date"
        ),
        "patient.sex": FieldSpec("text", note="the patient's sex, as printed."),
        "patient.language": FieldSpec("text", note="the patient's language, as printed."),
        "patient.interpreter_needed": yes_no(
            "yes or no, only when the page says whether one is needed."
        ),
        "patient.record_number": FieldSpec(
            "id", note="the sender's record number for the patient (MRN)."
        ),
        "patient.address": FieldSpec("text", note="the patient's address."),
        "patient.email": FieldSpec("text", note="the patient's email address."),
        "patient.phones": FieldSpec("phone", note=_PHONES),
    }


def guardian_fields(name_and_phones_critical: bool) -> dict[str, FieldSpec]:
    return {
        "guardians.name": FieldSpec("name", name_and_phones_critical, note="the person's name."),
        "guardians.relationship": FieldSpec(
            "text", note="the person's relationship to the patient, as printed."
        ),
        "guardians.legal_guardian": yes_no(
            "yes or no, only when the page says whether this person is one."
        ),
        "guardians.email": FieldSpec("text", note="the person's email address."),
        "guardians.address": FieldSpec("text", note="the person's address."),
        "guardians.phones": FieldSpec("phone", name_and_phones_critical, note=_PHONES),
    }


def coverage_fields() -> dict[str, FieldSpec]:
    return {
        "coverages.level": FieldSpec(
            "text", note="the coverage's level, as printed (Primary, Secondary)."
        ),
        "coverages.payer": FieldSpec("text", True, note="the payer."),
        "coverages.plan": FieldSpec("text", note="the plan."),
        "coverages.member_id": FieldSpec(
            "id",
            True,
            note="the member's or subscriber's ID for this coverage (Member ID, Subscriber ID).",
        ),
        "coverages.group": FieldSpec("id", note="the group number."),
        "coverages.relationship": FieldSpec(
            "text", note="the patient's relationship to the subscriber, as printed."
        ),
        "coverages.subscriber_name": FieldSpec("name", note="the subscriber's name."),
        "coverages.subscriber_birth_date": FieldSpec(
            "date", note="the subscriber's date of birth.", check="birth_date"
        ),
        "coverages.subscriber_ssn": FieldSpec(
            "ssn", note="the subscriber's Social Security number."
        ),
        "coverages.effective_from": FieldSpec("date", note="the date the coverage starts."),
        "coverages.effective_to": FieldSpec("date", note="the date the coverage ends."),
    }
