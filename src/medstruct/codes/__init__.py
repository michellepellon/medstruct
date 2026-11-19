# Tables of billing codes a specialty expects, each code with the dates it is valid on,
# and the code lists that ship inside the package: ABA codes, ICD-10-CM and ICD-9-CM.
import csv
import gzip
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from functools import cache
from importlib.resources import files
from types import MappingProxyType

# A period a code is valid in: its first and last day, either open when None.
_Period = tuple[date | None, date | None]


def _code(text: str) -> str:
    return text.strip().upper()


@dataclass(frozen=True)
class CodeTable:
    """The billing codes a specialty expects, each with the periods it is valid in.

    `periods` maps a code to its periods; a period is (first day, last day), and None leaves
    that end open. Codes are matched without case and outer spaces. The table is kept as a
    read-only copy.
    """

    periods: Mapping[str, tuple[_Period, ...]]

    def __post_init__(self) -> None:
        # Codes that differ only in case or outer spaces are one code, with all their periods.
        table: dict[str, tuple[_Period, ...]] = {}
        for code, periods in self.periods.items():
            table[_code(code)] = table.get(_code(code), ()) + tuple(periods)
        object.__setattr__(self, "periods", MappingProxyType(table))

    def lists(self, code: str, on: date) -> bool:
        """Whether the table lists this code on this date."""
        return any(
            (start is None or start <= on) and (end is None or on <= end)
            for start, end in self.periods.get(_code(code), ())
        )

    @classmethod
    def from_csv(cls, text: str) -> "CodeTable":
        """A table from CSV text with the columns code, valid_from and valid_to.

        Dates are ISO dates (2026-01-01); a blank date leaves that end open. A code may have
        a row for each period it is valid in.
        """
        table: dict[str, list[_Period]] = {}
        for row in csv.DictReader(text.splitlines()):
            period = (_optional_date(row["valid_from"]), _optional_date(row["valid_to"]))
            table.setdefault(row["code"], []).append(period)
        return cls({code: tuple(periods) for code, periods in table.items()})


def _optional_date(text: str) -> date | None:
    return date.fromisoformat(text) if text else None


# The codes of ABA therapy, with the dates each is billed on.
ABA_CODES = CodeTable.from_csv(
    files(__name__).joinpath("aba_codes.csv").read_text(encoding="utf-8")
)


def _packed_codes(name: str) -> frozenset[str]:
    """The codes of a gzip-compressed list in the package, one code per line."""
    packed = files(__name__).joinpath(name).read_bytes()
    return frozenset(gzip.decompress(packed).decode("ascii").split())


@cache
def icd10cm_codes() -> frozenset[str]:
    """Every ICD-10-CM code that exists in US fiscal year 2026 or 2027 (2025-10-01 to
    2027-09-30), headers and billable codes alike: upper case, without the dot.

    The list is read from the package on first use and kept. README.md beside it says where it
    comes from and how to refresh it.
    """
    return _packed_codes("icd10cm_fy2026_fy2027.txt.gz")


@cache
def icd9cm_codes() -> frozenset[str]:
    """Every ICD-9-CM diagnosis code of version 32, the last, with the categories and
    subcategories above them: upper case, without the dot.

    The list is read from the package on first use and kept. It is frozen: ICD-10-CM replaced
    ICD-9-CM on 2015-10-01. README.md beside it says where it comes from.
    """
    return _packed_codes("icd9cm_v32_dx.txt.gz")
