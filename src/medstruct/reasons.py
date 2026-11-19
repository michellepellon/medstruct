# Every reason the library can give for a person to look, declared once: a stable code
# a program acts on, and the plain-words sentence a person reads.
from typing import NamedTuple

from medstruct.result import Reason


class Why(NamedTuple):
    """One reason the library can give: its code and its sentence.

    A sentence may hold placeholders, such as `{page}`, that `about` fills in. What fills them
    is a number or a type's name, never text from a page.
    """

    code: str
    text: str

    def about(
        self, field: str | None = None, *, critical: bool = False, **values: object
    ) -> Reason:
        """The reason, about a field when one is named, with the sentence's placeholders filled."""
        return Reason(
            code=self.code, reason=self.text.format(**values), field=field, critical=critical
        )


# Where the first read and the verifying reads of the critical fields differ, or fall short.
READS_DISAGREE = Why("reads_disagree", "the reads disagree")
ITEM_COUNTS_DIFFER = Why("item_counts_differ", "the reads found a different number of items")
NOT_REPORTED = Why("not_reported", "a read did not report it")
VERIFY_FAILED = Why("verify_failed", "a verifying read failed")

# What one reading says, or how it falls short.
MODEL_UNSURE = Why("model_unsure", "the model is unsure")
READ_TWICE = Why("read_twice", "read twice in one answer with different values")
CENTURY_IN_DOUBT = Why("century_in_doubt", "a two-digit year could be another century")
NOT_CONVERTED = Why("not_converted", "could not be read as a {type}")
CANNOT_BE_READ = Why("cannot_be_read", "cannot be read")
PAGE_NOT_SHOWN = Why("page_not_shown", "its page is not one the read was shown")
FITS_NO_FIELD = Why("fits_no_field", "an entry in the reading fits no field")
COUNT_AND_ITEMS_DIFFER = Why("count_and_items_differ", "the list's count and its items differ")
EMPTY_ITEM = Why("empty_item", "an item of the list is empty")

# Why a document has no data, or only part of it.
DECLINED = Why("declined", "the model declined to read this document")
UNPARSED = Why("unparsed", "the reading could not be parsed")
CUT_SHORT = Why("cut_short", "the model's answer was cut short")
PAGES_UNREAD = Why("pages_unread", "only the first {sent} of {pages} pages were read")
NO_FORMAT = Why("no_format", "no format for this kind of document")

# About the file as a whole, from sorting its pages.
NO_DOCUMENT = Why("no_document", "the file holds no document")
PAGE_FITS_NO_DOCUMENT = Why("page_fits_no_document", "page {page} fits no document")
NEVER_STARTED = Why("never_started", "page {page} continues a document that never started")
BLANK_PAGE_HAS_MARKS = Why(
    "blank_page_has_marks", "page {page} was called blank and was not read, but it has marks on it"
)

# The fixed checks on a document's data.
START_AFTER_END = Why("start_after_end", "start is after end")
FUTURE_BIRTH = Why("future_birth", "birth date is in the future")
FAILS_NPI_CHECK = Why("fails_npi_check", "fails the NPI check")
NOT_A_DIAGNOSIS_CODE = Why("not_a_diagnosis_code", "does not have the form of a diagnosis code")
DIAGNOSIS_CODE_NOT_LISTED = Why(
    "diagnosis_code_not_listed",
    "diagnosis code is not in the ICD-10-CM lists for fiscal years 2026 and 2027 "
    "or the ICD-9-CM list",
)
CODE_NOT_LISTED = Why("code_not_listed", "billing code is not in the table for these dates")
PHONE_NOT_TEN_DIGITS = Why("phone_not_ten_digits", "phone number does not have ten digits")
