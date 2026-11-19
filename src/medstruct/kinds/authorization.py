# The authorization kind: a payer's decision on requested services.
# Holds its model, its field list with each field's note, and its lists.
from typing import Literal

from pydantic import Field

from medstruct.checks import CodeInTable, NpiWhenLabelled, StartNotAfterEnd
from medstruct.kinds.base import Date, Extracted, FieldSpec, Kind, Number, Text
from medstruct.kinds.common import (
    DIAGNOSES_ITEM,
    IDENTIFIERS_ITEM,
    Diagnosis,
    Identifier,
    diagnosis_fields,
    identifier_fields,
)

Decision = Literal["approved", "partly_approved", "denied", "pended"]


class Member(Extracted):
    name: Text = None
    id: Text = None
    id_label: Text = None
    birth_date: Date = None


class ProviderRef(Extracted):
    name: Text = None
    number: Text = None
    number_label: Text = None


class Facility(Extracted):
    name: Text = None


class Period(Extracted):
    start: Date = None
    end: Date = None


class AuthorizedPeriod(Period):
    end_rule: Text = None
    note: Text = None


class Total(Extracted):
    quantity: Number = None
    unit: Text = None


class Service(Extracted):
    code: Text = None
    description: Text = None
    modifiers: Text = None
    requested_quantity: Number = None
    approved_quantity: Number = None
    denied_quantity: Number = None
    total_quantity: Number = None
    frequency: Text = None
    frequency_quantity: Number = None
    unit: Text = None
    unit_size: Text = None
    status: Text = None
    start: Date = None
    end: Date = None
    reference: Text = None
    printed: Text = None


class Authorization(Extracted):
    decision: Decision | None = None
    decision_wording: Text = None
    payer: Text = None
    reviewer: Text = None
    authorization_class: Text = None
    authorization_type: Text = None
    place_of_service: Text = None
    identifiers: list[Identifier] = Field(default_factory=list)
    member: Member | None = None
    requesting_provider: ProviderRef | None = None
    servicing_provider: ProviderRef | None = None
    facility: Facility | None = None
    notice_date: Date = None
    request_received_date: Date = None
    review_date: Date = None
    requested_period: Period | None = None
    authorized_period: AuthorizedPeriod | None = None
    total: Total | None = None
    diagnoses: list[Diagnosis] = Field(default_factory=list)
    services: list[Service] = Field(default_factory=list)
    information_requested: Text = None
    information_due_date: Date = None
    denial_reason: Text = None
    policy_cited: Text = None
    dispute_options: Text = None
    appeal_deadline: Date = None
    notes: Text = None


_NUMBER_LABEL = (
    "the printed label of that number: NPI, or Provider Name and Number when one label covers both."
)


def _provider(role: str, name_note: str) -> dict[str, FieldSpec]:
    return {
        f"{role}.name": FieldSpec("name", note=name_note),
        f"{role}.number": FieldSpec("id", note="that provider's number."),
        f"{role}.number_label": FieldSpec("text", note=_NUMBER_LABEL),
    }


FIELDS = {
    "decision": FieldSpec(
        "choice",
        True,
        note=(
            "the one overall decision the page states. A status line (Auth Status: Approved), "
            "a sentence (The request was approved), or a notice that the request is incomplete "
            "or that information is still needed (pended) each state one. A page that gives "
            "only units or statuses per service line states none: then decision is blank, "
            "whatever the lines say."
        ),
    ),
    "decision_wording": FieldSpec(
        "text",
        note="the words that state the decision, as printed, with their label when they have one.",
    ),
    "payer": FieldSpec("text", note="the health plan."),
    "reviewer": FieldSpec(
        "text", note="another company that reviews for the plan, when the page names one."
    ),
    "authorization_class": FieldSpec("text", note="the authorization's class, as printed."),
    "authorization_type": FieldSpec("text", note="the authorization's type, as printed."),
    "place_of_service": FieldSpec("text", note="the place of service, as printed."),
    **identifier_fields(value_critical=True),
    "member.name": FieldSpec("name", True, note="the member's name."),
    "member.id": FieldSpec("id", True, note="the member's ID."),
    "member.id_label": FieldSpec(
        "text", note="the printed label of the member's ID (Member ID, Medicaid ID)."
    ),
    "member.birth_date": FieldSpec("date", note="the member's date of birth.", check="birth_date"),
    **_provider("requesting_provider", "the provider who asked for the services."),
    **_provider(
        "servicing_provider",
        "the provider who gives the services. A provider printed with no role goes here.",
    ),
    "facility.name": FieldSpec("text", note="a facility printed by name."),
    "notice_date": FieldSpec("date", note="the date of the notice or letter."),
    "request_received_date": FieldSpec(
        "date", note="the date labelled as the day the request was received."
    ),
    "review_date": FieldSpec("date", note="the date labelled as the review date."),
    "requested_period.start": FieldSpec(
        "date", note="the start of dates the page calls requested or proposed."
    ),
    "requested_period.end": FieldSpec(
        "date", note="the end of dates the page calls requested or proposed."
    ),
    "authorized_period.start": FieldSpec(
        "date",
        True,
        note=(
            "the start of any period printed for the authorization as a whole that is not "
            "called requested or proposed: dates of service, authorized dates, approved dates."
        ),
    ),
    "authorized_period.end": FieldSpec(
        "date",
        True,
        note="the end of that period. When the end is a rule and not a date, this is blank.",
    ),
    "authorized_period.end_rule": FieldSpec(
        "text",
        note=(
            "the rule as printed when the period ends by a rule and not a date (through the "
            "earlier of discharge or 6 months from the start date)."
        ),
    ),
    "authorized_period.note": FieldSpec(
        "text", note="a printed remark that the period was cut short."
    ),
    "total.quantity": FieldSpec(
        "number",
        True,
        note="one total for the whole authorization, printed apart from any service line.",
    ),
    "total.unit": FieldSpec(
        "text",
        True,
        note=(
            "the unit word printed right beside the total's number (1040 Units). A unit word "
            "that is only part of the total's label (Authorized Units/Visits: 1040) is not "
            "copied: then this is blank."
        ),
    ),
    **diagnosis_fields(),
    "services.code": FieldSpec(
        "code", True, note="the row's billing code alone, without its modifiers."
    ),
    "services.description": FieldSpec("text", note="the row's description, as printed."),
    "services.modifiers": FieldSpec(
        "text", note="every modifier on the row, as printed, in one text."
    ),
    "services.requested_quantity": FieldSpec(
        "number",
        True,
        note="a quantity in a column whose heading says requested (Req Units, Qty Req'd).",
    ),
    "services.approved_quantity": FieldSpec(
        "number",
        True,
        note="a quantity in a column whose heading says approved (Apprv Units, Qty Approved).",
    ),
    "services.denied_quantity": FieldSpec(
        "number", True, note="a quantity in a column whose heading says denied."
    ),
    "services.total_quantity": FieldSpec(
        "number",
        True,
        note=(
            "a quantity in a column whose heading says total, or whose heading is a bare "
            "Units or Quantity."
        ),
    ),
    "services.frequency": FieldSpec(
        "text", True, note="the period word of a rate, as printed (Week, Weekly, Monthly)."
    ),
    "services.frequency_quantity": FieldSpec(
        "number", True, note="a rate per period, when printed as its own number."
    ),
    "services.unit": FieldSpec(
        "text",
        True,
        note=(
            "the unit word printed for the row (Unit, Units, Visits, Hours), only when it "
            "stands in a cell of the row or in a column of its own (a Unit or Frequency "
            "Qualifier column). A unit word that is only part of a quantity column's heading "
            "(Req Units, Apprv Units, Total Units) is not copied: then this is blank."
        ),
    ),
    "services.unit_size": FieldSpec("text", note="the size of one unit, when printed (15min)."),
    "services.status": FieldSpec(
        "text",
        True,
        note=(
            "the row's status or determination word, as printed (Approved, Denied, New, Existing)."
        ),
    ),
    "services.start": FieldSpec("date", True, note="the row's own start date."),
    "services.end": FieldSpec("date", True, note="the row's own end date."),
    "services.reference": FieldSpec(
        "id", True, note="the row's own reference or authorization number."
    ),
    "services.printed": FieldSpec(
        "text",
        note="the whole row as printed: its cells in reading order, one space between them.",
    ),
    "information_requested": FieldSpec(
        "text", note="the information the page asks for, as printed."
    ),
    "information_due_date": FieldSpec(
        "date", note="the date printed as the date that information is due."
    ),
    "denial_reason": FieldSpec("text", note="the reason given for a denial, as printed."),
    "policy_cited": FieldSpec("text", note="the policy or criteria the page cites, as printed."),
    "dispute_options": FieldSpec(
        "text",
        note=(
            "each printed way to dispute the decision, as printed, without a heading or a "
            "line that introduces the list."
        ),
    ),
    "appeal_deadline": FieldSpec("date", note="the date labelled as the deadline to appeal."),
    "notes": FieldSpec(
        "text",
        note=(
            "only the text printed under a label of its own for remarks, such as Remarks, "
            "Notes or Comments, as printed. Nothing else is a note: closing sentences, lines "
            "on whom to contact, instructions for a next request, disclaimers and "
            "confidentiality text are not read at all. Without such a label, this is blank."
        ),
    ),
}

AUTHORIZATION = Kind(
    "authorization",
    "a payer's answer to a request for services. It may approve, partly approve, deny, ask "
    "for more information, or list what is on file for a member.",
    Authorization,
    FIELDS,
    {
        "identifiers": IDENTIFIERS_ITEM,
        "diagnoses": DIAGNOSES_ITEM,
        "services": (
            "one item per printed row of the service table. Each quantity on a row goes under "
            "the field that matches its printed column heading; a row often fills only some "
            "of the quantity fields, and the rest are blank."
        ),
    },
    reading=(
        "An authorization is a payer's word on a request for services: an approval, a partial "
        "approval, a denial, a request for more information, or a list of what is on file."
    ),
    rules=(
        StartNotAfterEnd("authorized_period.start", "authorized_period.end"),
        StartNotAfterEnd("requested_period.start", "requested_period.end"),
        StartNotAfterEnd("services.start", "services.end"),
        NpiWhenLabelled("requesting_provider.number", "requesting_provider.number_label"),
        NpiWhenLabelled("servicing_provider.number", "servicing_provider.number_label"),
        CodeInTable(
            "services.code",
            "services.start",
            "services.end",
            "authorized_period.start",
            "authorized_period.end",
        ),
    ),
)
