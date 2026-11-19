# The guard against other libraries' loggers that write patient data at DEBUG: while
# one is enabled for DEBUG, the library loads no image file and sends no request.
import logging
from collections.abc import Sequence

from medstruct.errors import LoggerAtDebug


def refusal_at_debug(
    loggers: Sequence[str], *, would_log: str, undone: str, also: str = ""
) -> LoggerAtDebug | None:
    """The error to raise while one of these loggers is enabled for DEBUG, or None.

    `loggers` names each logger that writes content, and its parent. The message names the
    loggers to quiet: each one enabled for DEBUG, but for a child that only inherits that
    from a parent named too. `would_log` says what would be written, `undone` what the library
    did not do, and `also` anything more to do. The error is returned, not raised, so a
    caller that keeps its own frame out of every traceback can hand it on.
    """
    enabled = [name for name in loggers if logging.getLogger(name).isEnabledFor(logging.DEBUG)]
    to_quiet = [
        name
        for name in enabled
        if logging.getLogger(name).level or name.rpartition(".")[0] not in enabled
    ]
    if not to_quiet:
        return None
    return LoggerAtDebug(
        f"logging is at DEBUG for {' and '.join(map(repr, to_quiet))}, where {would_log} would "
        f"be logged, so {undone}; set the level of each above DEBUG, for example "
        f"logging.getLogger({to_quiet[0]!r}).setLevel(logging.INFO){also}"
    )
