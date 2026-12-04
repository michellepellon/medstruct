# The protocol every vision model meets, and the answer it gives back.
# The rest of the library reaches a model only through VisionModel.ask.
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from medstruct.pages import Page

# The form of a refusal's category. The Claude API has five today and may add more, so the
# form is checked and not the name; 40 is twice the longest of the five (reasoning_extraction).
_CATEGORY = re.compile(r"[a-z_]{1,40}")


@dataclass(frozen=True)
class ModelAnswer:
    """What a model answered, and the tokens it took.

    `data` is the JSON object the model gave. It is None when the model declined (then
    `declined` is true), when its answer stopped at the token cap (then `cut_short` is true),
    or when it gave no JSON object. `data` holds values read from a page, so printing an
    answer leaves it out.

    `request_id` is the endpoint's own ID for the request, which an operator can look up in
    the endpoint's records, or None when the endpoint gave none. It holds nothing from a page.

    `decline_category` is the endpoint's category for a refusal, such as `cyber` or
    `general_harms`, or None when it gave none. An answer keeps it only when it is a short
    lower-case name, of letters and underscores, 40 at most; anything else becomes None. So
    free text, such as the endpoint's explanation of a refusal, cannot reach a result or a
    printed answer by this field, whichever model gave the answer.
    """

    data: dict[str, Any] | None = field(repr=False)
    declined: bool
    input_tokens: int
    output_tokens: int
    cut_short: bool = False
    request_id: str | None = None
    decline_category: str | None = None

    def __post_init__(self) -> None:
        # Dropped without an error: an error raised here would hold the text in its frame.
        category = self.decline_category
        if not (isinstance(category, str) and _CATEGORY.fullmatch(category)):
            object.__setattr__(self, "decline_category", None)


class VisionModel(Protocol):
    """A model that reads page images.

    `ClaudeOnBedrock` is one. Any object with a `name` and this `ask` method will do, such as
    one that reaches another endpoint. The library calls `ask` from several threads at once on
    one model, so `ask` must be safe to call that way.
    """

    @property
    def name(self) -> str:
        """What a result records as the model that answered, such as the model ID sent."""
        ...

    def ask(
        self,
        *,
        instructions: str,
        pages: Sequence[Page],
        schema: dict[str, Any],
        effort: str,
    ) -> ModelAnswer:
        """Show the model the pages, then the instructions, and return its answer.

        Each page goes after a label "Page N:", N being its number in the file, because the
        instructions name pages that way. The answer is asked for in the JSON schema, at the
        given effort level. A refusal, or an answer that is not a JSON object, is returned as
        an answer, not raised. Safe to call from several threads at once.

        Raises:
            ModelError: the request failed. Its `request_id` is the endpoint's ID for the
                request, when it gave one.
        """
        ...
