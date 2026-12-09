"""Pin an immutable evidence batch, queue a review, then score against that batch."""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.event_book import editable
from domain.floor_state import for_event
from domain.hall_text_model import MIN_SAMPLES_PER_HALL, basis_digest, classify, sample_counts
from domain.placards import card

MAX_EVIDENCE_ROWS = 300
TASK_KIND = "review_banquet_placard"


def submit(conn, code):
    plate = card(conn, code)
    editable(conn, plate["event"])
    job = enqueue(conn, TASK_KIND, {"placard": code})
    batch = _snapshot(conn, plate["event"])
    conn.execute(
        "INSERT INTO review_tickets(job,batch,placard,event) VALUES (%s,%s,%s,%s)",
        (job["id"], batch["id"], code, plate["event"]),
    )
    return {"id": job["id"], "kind": TASK_KIND, "status": "queued", "batch": batch["id"]}


def calculate(conn, code, job_id):
    plate = card(conn, code)
    event = editable(conn, plate["event"])
    review = next(row for row in for_event(conn, plate["event"], event["active_edition"])
                  if row["guest_code"] == plate["guest_code"])
    if review["expected"] is None:
        raise DomainError(409, "Removed guest has no text on this roster edition; send the card to storage")
    ticket = conn.execute(
        "SELECT * FROM review_tickets WHERE job=%s AND placard=%s", (job_id, code)
    ).fetchone()
    if ticket is None:
        raise DomainError(409, "Review ticket has no pinned evidence batch")
    batch = conn.execute("SELECT * FROM review_batches WHERE id=%s", (ticket["batch"],)).fetchone()
    if batch is None:
        raise DomainError(409, "Pinned evidence batch is missing")
    return {
        "placard": code, "edition": event["active_edition"], "status": review["status"],
        "expected_hall": review["expected"]["hall"], "observed_hall": review["found"]["observed_hall"],
        "batch": {"id": batch["id"], "basis_sha256": batch["basis_sha256"],
                  "sample_counts": batch["sample_counts"], "sample_size": batch["sample_size"],
                  "derivation": batch["derivation"], "inherited_batch": batch["inherited_batch"]},
        **classify(batch["evidence"], review["expected"]["placard_text"]),
    }


def batches(conn, event):
    """List pinned bases by batch number, newest last."""
    return conn.execute(
        """
        SELECT b.id,b.basis_sha256,b.sample_counts,b.sample_size,b.derivation,b.inherited_batch,
               b.created_at,(SELECT count(*) FROM review_tickets t WHERE t.batch=b.id) AS ticket_count
        FROM review_batches b WHERE b.event=%s ORDER BY b.id
        """, (event,),
    ).fetchall()


def batch(conn, event, batch_id):
    """Re-open a pinned basis by batch number for audit."""
    row = conn.execute(
        "SELECT * FROM review_batches WHERE id=%s AND event=%s", (batch_id, event)
    ).fetchone()
    if row is None:
        raise DomainError(404, "Review batch not found")
    ticket_count = conn.execute(
        "SELECT count(*) AS n FROM review_tickets WHERE batch=%s", (batch_id,)
    ).fetchone()["n"]
    return {
        "id": row["id"], "basis_sha256": row["basis_sha256"], "sample_counts": row["sample_counts"],
        "sample_size": row["sample_size"], "derivation": row["derivation"],
        "inherited_batch": row["inherited_batch"], "created_at": row["created_at"],
        "ticket_count": ticket_count, "evidence": row["evidence"],
    }


def _evidence(conn, event):
    return conn.execute(
        """
        SELECT a.reference,a.hall,a.dispatch_text FROM announcement_examples a
        JOIN dining_halls h ON h.code=a.hall WHERE h.event=%s ORDER BY a.reference
        """, (event,),
    ).fetchall()


def _complete(rows):
    counts = sample_counts(rows)
    return len(counts) >= 2 and min(counts.values()) >= MIN_SAMPLES_PER_HALL


def _cap(rows, limit):
    """Trim the basis to `limit` rows without starving a small hall.

    Every hall keeps its minimum, and the remaining slots are shared in
    proportion to each hall's extra notes.  The result depends only on the
    corpus contents, not on arrival order, so the same corpus always yields
    the same basis (and therefore the same basis digest).
    """
    if len(rows) <= limit:
        return rows
    halls = sorted({row["hall"] for row in rows})
    by_hall = {hall: [row for row in rows if row["hall"] == hall] for hall in halls}
    floor_rows = MIN_SAMPLES_PER_HALL * len(halls)
    if limit < floor_rows:
        return rows[:limit]
    spare = limit - floor_rows
    extra = {hall: len(by_hall[hall]) - MIN_SAMPLES_PER_HALL for hall in halls}
    pool = sum(extra.values())
    quotas = {hall: MIN_SAMPLES_PER_HALL for hall in halls}
    if pool:
        shares = {hall: spare * extra[hall] / pool for hall in halls}
        for hall in halls:
            quotas[hall] += int(shares[hall])
        for hall in sorted(halls, key=lambda h: (-(shares[h] - int(shares[h])), h)):
            if sum(quotas.values()) >= limit:
                break
            if quotas[hall] < len(by_hall[hall]):
                quotas[hall] += 1
    while sum(quotas.values()) < limit:
        progressed = False
        for hall in halls:
            if sum(quotas.values()) >= limit:
                break
            if quotas[hall] < len(by_hall[hall]):
                quotas[hall] += 1
                progressed = True
        if not progressed:
            break
    chosen = []
    for hall in halls:
        chosen.extend(by_hall[hall][: quotas[hall]])
    chosen.sort(key=lambda row: (str(row["reference"]), str(row["hall"])))
    return chosen


def _pin(conn, event, rows, derivation, inherited):
    basis = basis_digest(rows)
    existing = conn.execute(
        """
        SELECT * FROM review_batches WHERE event=%s AND basis_sha256=%s AND derivation=%s
          AND inherited_batch IS NOT DISTINCT FROM %s
        """, (event, basis, derivation, inherited),
    ).fetchone()
    if existing is not None:
        return existing
    return conn.execute(
        """
        INSERT INTO review_batches(event,basis_sha256,sample_counts,sample_size,derivation,
                                    inherited_batch,evidence)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *
        """,
        (event, basis, Jsonb(sample_counts(rows)), len(rows), derivation, inherited, Jsonb(rows)),
    ).fetchone()


def _snapshot(conn, event):
    """Pin one complete basis per ticket, serialized per banquet.

    The transaction-level advisory lock makes an overlapping late import and
    review strictly ordered: the review reads either the whole import or none
    of it, and its basis is frozen before the job is queued.  When the live
    corpus is too thin, the ticket re-pins the newest complete basis as a
    derived ('previous') batch so the ticket still has exactly one basis.
    """
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('review-batch'),hashtext(%s))", (event,))
    rows = _evidence(conn, event)
    if _complete(rows):
        return _pin(conn, event, _cap(rows, MAX_EVIDENCE_ROWS), "current", None)
    previous = conn.execute(
        "SELECT * FROM review_batches WHERE event=%s AND derivation='current' ORDER BY id DESC LIMIT 1",
        (event,),
    ).fetchone()
    if previous is None:
        raise DomainError(409, "Hall screening requires at least three sample announcements per hall")
    return _pin(conn, event, previous["evidence"], "previous", previous["id"])
