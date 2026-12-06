from __future__ import annotations

import logging

from newsletter.db import connection

log = logging.getLogger(__name__)


def purge_old_signup_events(*, days: int = 90) -> int:
    """Enforce the privacy page's retention limit for abuse hashes."""
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM signup_events
                WHERE created_at < now() - make_interval(days => %s)
                """,
                (days,),
            )
            count = cur.rowcount
    if count:
        log.info("Purged %s sign-up event(s) older than %s days", count, days)
    return count
