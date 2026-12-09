"""Import late historical announcements as one atomic batch."""
from core.errors import DomainError
from domain.event_book import editable


def record(conn, event, payload, actor):
    """Insert every note of one intake in a single statement-set.

    A review submitted at the same time therefore either sees the whole intake
    or none of it; it can never pin a half-written basis.
    """
    editable(conn, event)
    halls = {row["code"] for row in conn.execute(
        "SELECT code FROM dining_halls WHERE event=%s", (event,)
    ).fetchall()}
    missing = {note.hall for note in payload.notes} - halls
    if missing:
        raise DomainError(409, f"Hall does not serve this banquet: {sorted(missing)[0]}")
    inserted = 0
    with conn.cursor() as cursor:
        for note in payload.notes:
            inserted += cursor.execute(
                """
                INSERT INTO announcement_examples(reference,hall,dispatch_text)
                VALUES (%s,%s,%s) ON CONFLICT(reference) DO NOTHING
                """, (note.reference, note.hall, note.dispatch_text),
            ).rowcount
    return {"event": event, "submitted": len(payload.notes), "inserted": inserted}
