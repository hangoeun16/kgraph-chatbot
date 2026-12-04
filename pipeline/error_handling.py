"""Safe diagnostics and user messages for pipeline boundary failures."""

import logging
import re
import traceback

import openai
from neo4j.exceptions import Neo4jError, ServiceUnavailable
from pydantic import ValidationError


_OPENAI_KEY = re.compile(r"\bsk-[A-Za-z0-9_.*-]+")
_AUTHORIZATION = re.compile(
    r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"
)


def safe_exception_detail(exc: BaseException) -> str:
    """Return diagnostic text with credentials removed."""
    detail = _OPENAI_KEY.sub("sk-[redacted]", str(exc))
    detail = _AUTHORIZATION.sub(r"\1[redacted]", detail)
    return detail[:2000]


def log_pipeline_exception(
    logger: logging.Logger,
    exc: BaseException,
    *,
    stage: str,
    story_id: str,
) -> None:
    """Log exception type, sanitized detail, and the full traceback frames."""
    stack = "".join(traceback.format_tb(exc.__traceback__))
    logger.error(
        "Chat pipeline failed stage=%s story_id=%s exception=%s detail=%s\n%s",
        stage,
        story_id,
        type(exc).__name__,
        safe_exception_detail(exc),
        stack,
    )


def user_error_message(exc: BaseException, *, stage: str) -> str:
    """Translate known operational failures without exposing internals."""
    before_graph_write = stage in {
        "moderation",
        "state_read",
        "family_extraction",
        "timeline_detection",
        "conflict_detection",
        "extraction",
    }
    if isinstance(exc, openai.AuthenticationError):
        if before_graph_write:
            return (
                "The AI service rejected the server credentials. No story changes "
                "were made. Please ask the application administrator to "
                "check the OpenAI configuration."
            )
        return (
            "The story update may have been saved, but the AI response service "
            "rejected the server credentials. Refresh the Character Map and ask "
            "the application administrator to check the OpenAI configuration."
        )
    if isinstance(exc, openai.RateLimitError):
        return (
            "The AI service is temporarily at its usage limit. "
            + ("No story changes were made. " if before_graph_write else "")
            + "Please try again later."
        )
    if isinstance(exc, (openai.APIConnectionError, openai.APITimeoutError)):
        return (
            "The AI service could not be reached. "
            + ("No story changes were made. " if before_graph_write else "")
            + "Please try again."
        )
    if isinstance(exc, (openai.BadRequestError, ValidationError)):
        return (
            "The request could not be understood safely, so no story changes "
            "were made. Please rephrase it and try again."
        )
    if isinstance(exc, (Neo4jError, ServiceUnavailable)):
        return (
            "The story database could not complete the operation safely. "
            "Refresh the Character Map before retrying."
        )
    return (
        "The request could not be completed safely. "
        "Refresh the Character Map and try again."
    )
