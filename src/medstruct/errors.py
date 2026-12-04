# The errors the library raises, all under one base class.
# Messages never carry page text or extracted values.
from medstruct.result import Step


class MedstructError(Exception):
    """Base class for every error the library raises on purpose."""


class UnreadableFile(MedstructError):
    """The file cannot be read, or is not a PDF or an image the library can open and draw."""


class TooManyPages(MedstructError):
    """The file has more pages than the limit allows; `limit` holds the limit.

    The library stops counting a file's pages one past the limit, so it does not always know
    how many there are, and the message names only the limit.
    """

    def __init__(self, limit: int):
        super().__init__(f"the file has more than {limit} pages")
        self.limit = limit


class LoggerAtDebug(MedstructError):
    """A logger of another library that writes patient data at DEBUG is enabled for DEBUG, so
    the library did not go on: it loaded no image file, or sent no request. The message names
    the logger and says how to quiet it."""


class ModelError(MedstructError):
    """A model request failed, or an answer the library cannot do without was unusable.

    `status` is the HTTP status when the endpoint gave one. `request_id` is the endpoint's
    own ID for the request that failed, which an operator can look up in the endpoint's
    records, or None when the endpoint gave none.

    `steps` holds the requests a read had sent when `Reader.read` raises the error, the
    failed one among them, numbered as a result numbers its steps: what a failed file cost,
    and which requests to look up. A sort the model declined leaves no result, so its step
    here is the one record of the refusal's category (`Step.decline_category`).
    `steps` is empty on an error as a model raises it.
    The library sets `steps` on the error it receives, so a model must raise a new error for
    each request, never one shared instance: two reads that failed together would overwrite
    each other's steps. None of
    the three holds anything from a page.
    """

    def __init__(self, message: str, *, status: int | None = None, request_id: str | None = None):
        super().__init__(message)
        self.status = status
        self.request_id = request_id
        self.steps: list[Step] = []
