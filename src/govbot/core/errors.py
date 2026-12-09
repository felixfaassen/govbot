"""The five error codes: exceptions adapters raise, and the result the model receives."""

from typing import Any


class GovbotError(Exception):
    code = "internal"
    retryable = False

    def __init__(
        self, message: str, *, url: str | None = None, status: int | None = None
    ):
        super().__init__(message)
        self.message = message
        self.url = url
        self.status = status


class InvalidInput(GovbotError):
    code = "invalid_input"


class NotFound(GovbotError):
    code = "not_found"


class SourceUnavailable(GovbotError):
    code = "source_unavailable"
    retryable = True


class SourceError(GovbotError):
    code = "source_error"


_CANNOT_RETRIEVE = (
    "Tell the user this information cannot be retrieved right now. "
    "Do not answer from memory and do not guess. Reference: {request_id}."
)


def instruction(tool: str, code: str, message: str, request_id: str) -> str:
    if code == "invalid_input":
        return (
            f"Error in {tool}: {message} Correct the arguments and call the tool again."
        )
    if code == "not_found":
        return (
            f"Error in {tool}: {message} Tell the user this item was not found. "
            "Do not guess its content."
        )
    what = {
        "source_unavailable": "the source could not be reached",
        "source_error": "the source returned data that could not be read",
    }.get(code, "an internal error occurred")
    return f"Error in {tool}: {what}. " + _CANNOT_RETRIEVE.format(request_id=request_id)


def error_object(code: str, message: str, request_id: str) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "retryable": code == "source_unavailable",
            "request_id": request_id,
        }
    }
