# A specialty: who receives the files and the kinds of document they get.
from dataclasses import dataclass

from medstruct.codes import ABA_CODES, CodeTable
from medstruct.kinds.authorization import AUTHORIZATION
from medstruct.kinds.base import Kind
from medstruct.kinds.face_sheet import FACE_SHEET
from medstruct.kinds.referral import REFERRAL
from medstruct.kinds.unread import (
    CLINICAL_NOTE,
    COVER_SHEET,
    DIAGNOSTIC_EVALUATION,
    INSURANCE_CARD,
    JUNK,
    OTHER,
    PAYER_NOTICE,
    RECORDS_REQUEST,
)


@dataclass(frozen=True)
class Specialty:
    """Who receives the files, and the kinds of document a reader sorts them into.

    `name` is a short name for the specialty, such as "general" or "aba". `setting` names
    who receives the files, in words that follow "received by" ("a healthcare provider");
    the instructions to the model say it. `kinds` are offered to the sorter in this order,
    each with its description. Kind names are unique, and one kind is named `other` and has
    no model: the sorter is told to use it for a document that fits none of the others.
    Since its description says "none of the kinds above", it is the last kind. A specialty
    checks all this, and that it has a name and a setting, when built, and raises
    ValueError. `code_table` holds the billing codes the specialty expects; a kind's
    CodeInTable rule checks against it, and without one no billing code is checked.

    To serve another specialty, keep the built-in kinds and add your own before `other`:
    `Specialty("dental", "a dental practice", (*GENERAL.kinds[:-1], MY_KIND,
    GENERAL.kind("other")))`.
    """

    name: str
    setting: str
    kinds: tuple[Kind, ...]
    code_table: CodeTable | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kinds", tuple(self.kinds))
        if not self.name.strip() or not self.setting.strip():
            raise ValueError(f"specialty {self.name}: it needs a name and a setting")
        names = [k.name for k in self.kinds]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            raise ValueError(f"specialty {self.name}: more than one kind is named {twice[0]}")
        if OTHER.name not in names or self.kind(OTHER.name).model is not None:
            raise ValueError(f"specialty {self.name}: it needs a kind named other with no model")
        if names[-1] != OTHER.name:
            raise ValueError(f"specialty {self.name}: other must be the last kind")

    def kind(self, name: str) -> Kind:
        """The kind with this name. Raises KeyError for a name that is not one of its kinds."""
        for k in self.kinds:
            if k.name == name:
                return k
        raise KeyError(name)


_BUILT_IN = (
    AUTHORIZATION,
    REFERRAL,
    FACE_SHEET,
    CLINICAL_NOTE,
    DIAGNOSTIC_EVALUATION,
    INSURANCE_CARD,
    RECORDS_REQUEST,
    PAYER_NOTICE,
    COVER_SHEET,
    JUNK,
    OTHER,
)

GENERAL = Specialty("general", "a healthcare provider", _BUILT_IN)
ABA = Specialty("aba", "a provider of ABA therapy", _BUILT_IN, code_table=ABA_CODES)
