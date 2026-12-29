"""Helpers for the scheduled jobs that handle every organization (kiconiaworks/kippo#153)."""

import datetime
import logging
from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from accounts.models import KippoOrganization

logger = logging.getLogger(__name__)

SCHEDULED_EVENT_TYPE = "Scheduled Event"
REPORT_HOUR = 9
WORKDAYS = (0, 1, 2, 3, 4)  # Monday - Friday
MONDAY_ONLY = (0,)


def due_organizations(
    organizations: Iterable["KippoOrganization"], event: dict | None, weekdays: tuple[int, ...], hour: int = REPORT_HOUR
) -> Iterator["KippoOrganization"]:
    """The organizations for which it is now `hour` o'clock on one of `weekdays`, in their own timezone.

    Applies to runs started by the schedule (EventBridge), which has to be hourly for organizations outside Japan.
    A run started by hand has no schedule event and includes every organization.
    """
    is_scheduled = bool(event) and event.get("detail-type") == SCHEDULED_EVENT_TYPE
    scheduled_at = datetime.datetime.fromisoformat(event["time"]) if is_scheduled else None
    for organization in organizations:
        if scheduled_at:
            local_time = scheduled_at.astimezone(organization.get_timezone())
            if local_time.hour != hour or local_time.weekday() not in weekdays:
                continue
        yield organization


def run_for_each[T](job_name: str, items: Iterable[T], handle: Callable[[T], Any]) -> list[Any]:
    """Call `handle` for every item and return the results. An error is logged with the item, and the next item is handled.

    The error is not raised at the end: Lambda would run the whole job again, and the others would get their message twice.
    """
    results = []
    for item in items:
        try:
            results.append(handle(item))
        except Exception:
            logger.exception(f"{job_name} failed for ({getattr(item, 'name', item)}), continuing with the next")
    return results
