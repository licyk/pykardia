"""Decode the loader's declarative recovery policies and named host decisions."""

from datetime import timedelta
from typing import cast

from pykardia.core.config import Issue
from pykardia.core.recovery import Backoff, RecoveryPolicy
from pykardia.core.value import JsonValue


def recovery_issues(value: JsonValue) -> list[Issue]:
    """Validate only the fields used by the selected recovery mode."""
    if value is None:
        return []
    if not isinstance(value, dict):
        return [Issue("recovery must be an object", ["recovery"])]
    mode = value.get("mode")
    issues: list[Issue] = []

    def issue(key: str, message: str) -> None:
        """Preserve the field location for configuration diagnostics."""
        issues.append(Issue(message, ["recovery", key]))

    if mode == "retry":
        if "delayMs" in value and not positive(value["delayMs"]):
            issue("delayMs", "delayMs must be a positive integer")
        limit = value.get("maxRetries", 0)
        if type(limit) is not int or limit < 0:
            issue("maxRetries", "maxRetries must be a non-negative integer")
        if value.get("backoff", "fixed") not in ("fixed", "exponential"):
            issue("backoff", "backoff must be fixed or exponential")
    elif mode == "delays":
        delays = value.get("delayMs")
        if not isinstance(delays, list) or not delays or not all(positive(item) for item in delays):
            issue("delayMs", "delayMs must be a non-empty list of positive integers")
        if "windowMs" in value and not positive(value["windowMs"]):
            issue("windowMs", "windowMs must be a positive integer")
    elif mode == "host":
        handler = value.get("handler")
        if not isinstance(handler, str) or not handler:
            issue("handler", "handler must name a registered host callback")
    elif mode != "manual":
        issue("mode", "mode must be manual, retry, delays or host")
    return issues


def positive(value: JsonValue) -> bool:
    """Accept a strictly positive configuration integer."""
    return type(value) is int and value > 0


def read_recovery(value: JsonValue) -> RecoveryPolicy | str:
    """Build a policy from validated options, deferring named lookup to installation."""
    if not isinstance(value, dict):
        return RecoveryPolicy()
    mode = value.get("mode")
    if mode == "retry":
        return RecoveryPolicy.retry(
            timedelta(milliseconds=cast(int, value.get("delayMs", 1000))),
            cast(int | None, value.get("maxRetries")),
            Backoff(value.get("backoff", "fixed")),
        )
    if mode == "delays":
        window = cast(int | None, value.get("windowMs"))
        return RecoveryPolicy.retry_delays(
            [timedelta(milliseconds=n) for n in cast(list[int], value["delayMs"])],
            None if window is None else timedelta(milliseconds=window),
        )
    return cast(str, value["handler"]) if mode == "host" else RecoveryPolicy()
