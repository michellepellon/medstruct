# Public surface of the medstruct package: the reader, the specialties and what
# a kind is built from, the result types, the errors and the version.
from medstruct.errors import (
    LoggerAtDebug,
    MedstructError,
    ModelError,
    TooManyPages,
    UnreadableFile,
)
from medstruct.kinds import Extracted, FieldSpec, Kind
from medstruct.reader import Reader
from medstruct.result import (
    Document,
    FieldInfo,
    FileResult,
    Models,
    OtherRead,
    PageInfo,
    Reason,
    Setup,
    Source,
    Step,
    Usage,
)
from medstruct.specialty import ABA, GENERAL, Specialty
from medstruct.version import VERSION

__version__ = VERSION

__all__ = [
    "ABA",
    "GENERAL",
    "Document",
    "Extracted",
    "FieldInfo",
    "FieldSpec",
    "FileResult",
    "Kind",
    "LoggerAtDebug",
    "MedstructError",
    "ModelError",
    "Models",
    "OtherRead",
    "PageInfo",
    "Reader",
    "Reason",
    "Setup",
    "Source",
    "Specialty",
    "Step",
    "TooManyPages",
    "UnreadableFile",
    "Usage",
    "__version__",
]
