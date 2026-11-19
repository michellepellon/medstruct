# The library's version, from the installed package's metadata.
import importlib.metadata


def _version() -> str:
    """The installed package's version, or one that says it is unknown.

    A source tree on the path or a vendored copy has no package metadata, and the library
    must still import.
    """
    try:
        return importlib.metadata.version("medstruct")
    except importlib.metadata.PackageNotFoundError:
        return "0+unknown"


VERSION = _version()
