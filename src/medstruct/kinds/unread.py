# The eight built-in kinds that are sorted but not read: each is a name and what the
# sorter is told it is.
from medstruct.kinds.base import Kind

CLINICAL_NOTE = Kind("clinical_note", "a note about one visit, or a progress note.")
DIAGNOSTIC_EVALUATION = Kind(
    "diagnostic_evaluation",
    "a report of an evaluation that diagnoses a patient, with the instruments used, their "
    "scores and the diagnoses.",
)
INSURANCE_CARD = Kind("insurance_card", "a copy of an insurance card, front or back.")
RECORDS_REQUEST = Kind(
    "records_request",
    "a request for a patient's records, such as a disability claim packet or a release form.",
)
PAYER_NOTICE = Kind(
    "payer_notice",
    "a mailing from a payer that is about no patient: a bulletin, a survey, a provider "
    "directory check.",
)
COVER_SHEET = Kind(
    "cover_sheet",
    "a fax cover sheet: to, from, date, subject, page count, message. A cover sheet can run "
    "over several pages, and two can follow each other. A page that opens with a cover block "
    "of its own, such as its own To, From and Date lines or its own cover title, starts a new "
    "cover sheet. A page that only carries on the cover sheet before it does not.",
)
JUNK = Kind(
    "junk",
    "a fax nobody asked for, such as advertising, a sales offer, a scam, or a fax meant for "
    "someone else's business.",
)
# Every specialty needs this kind: the sorter is told to use it for what fits nothing else.
OTHER = Kind("other", "a document that fits none of the kinds above.")
