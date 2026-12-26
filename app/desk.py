"""What the operations desk sees: the list of chats, one chat with its history, and the four numbers.

Everything here only reads, and every query is for one TMS account. What the
desk can change is in app/conversation.py, under "What the desk does".
"""

import json
from datetime import datetime
from statistics import median

from app import db, events, outbox

PAGE_SIZE = 50

# The status filter: the name the page asks for, and the chats it means. A chat
# can be in more than one, because an open chat can also be flagged or taken over.
STATUSES = {
    "open": "c.state IN ('open', 'awaiting_confirmation', 'awaiting_pincode')",
    "flagged": "c.flagged IS NOT NULL",
    "taken_over": "c.taken_over_by IS NOT NULL",
    "resolved": "c.state = 'closed'",
    "opted_out": "c.state = 'opted_out'",
}

# Each chat together with the event that was written when it opened, which
# holds why the delivery failed.
CHATS = "FROM conversations c LEFT JOIN events s ON s.conversation_id = c.id AND s.kind = 'started'"
REASON = "json_extract(s.detail, '$.reason_code')"

# Which events are messages, and whose.
MESSAGES = {"message_in": "customer", "reply_out": "assistant", "reminder": "assistant", "desk_reply": "desk"}


def chats(tenant: str | None, status: str | None = None, reason: str | None = None, page: int = 1) -> tuple[list[dict], int]:
    """One page of this account's chats, the most recently active first, and how many match in all."""
    where, values = ["c.tenant = ?"], [tenant]
    if status in STATUSES:
        where.append(STATUSES[status])  # one of our own pieces of SQL, never the text that was asked for
    if reason:
        where.append(f"{REASON} = ?")
        values.append(reason)
    matching = f"{CHATS} WHERE {' AND '.join(where)}"
    with db.transaction() as connection:
        total = connection.execute(f"SELECT COUNT(*) {matching}", values).fetchone()[0]
        rows = connection.execute(
            f"SELECT c.*, {REASON} AS reason_code {matching} ORDER BY c.updated_at DESC, c.id LIMIT ? OFFSET ?",
            (*values, PAGE_SIZE, (max(page, 1) - 1) * PAGE_SIZE),
        ).fetchall()
    return [_chat(row) for row in rows], total


def reasons(tenant: str | None) -> list[str]:
    """Every reason a delivery of this account has failed for. These are what the reason filter offers."""
    with db.transaction() as connection:
        rows = connection.execute(
            f"SELECT DISTINCT {REASON} {CHATS} WHERE c.tenant = ? AND {REASON} IS NOT NULL ORDER BY 1", (tenant,)
        ).fetchall()
    return [row[0] for row in rows]


def chat(tenant: str | None, conversation_id: str) -> dict | None:
    """One chat of this account: its messages, and everything that happened to its delivery. None if there is none."""
    with db.transaction() as connection:
        row = connection.execute(
            f"SELECT c.*, {REASON} AS reason_code {CHATS} WHERE c.tenant = ? AND c.id = ?", (tenant, conversation_id)
        ).fetchone()
    if row is None:
        return None
    timeline = events.timeline(tenant, row["ndr_id"])
    messages = [
        {**event, "from": MESSAGES[event["kind"]]}
        for event in timeline
        if event["conversation_id"] == conversation_id and event["kind"] in MESSAGES
    ]
    return {**_chat(row), "messages": messages, "timeline": timeline}


def numbers(tenant: str | None) -> dict:
    """The four numbers at the top of the console, for one TMS account.

        contacted         failed deliveries we wrote to the customer about
        resolved          of those, the ones where what the customer said yes to is done in full
        rescued           of the resolved, the ones that are not a return to the seller
        time to resolve   from our first message to the TMS confirming: the middle value

    There is one row for each failed delivery. A customer's yes is on record
    with the writes it covers, and a delivery is resolved when the TMS has
    confirmed every write of one such yes. So a new address whose re-attempt
    was refused, is still waiting, or was never sent is not resolved. An
    opt-out is a write too, and is left out, because it is not an outcome for
    the delivery.

    A delivery with no yes on record is from before a yes was recorded. For
    it, the last thing on record about a write decides: resolved if that is
    the TMS confirming one.
    """
    with db.transaction() as connection:
        deliveries = connection.execute(
            "SELECT ndr_id, MIN(at) AS opened_at FROM events WHERE tenant = ? AND kind = 'started' GROUP BY ndr_id",
            (tenant,),
        ).fetchall()
        yeses = connection.execute(
            "SELECT ndr_id, detail FROM events WHERE tenant = ? AND kind = 'confirmed' ORDER BY id", (tenant,)
        ).fetchall()
        last_writes = connection.execute(
            "SELECT ndr_id, kind, at, detail FROM events WHERE id IN ("
            "   SELECT MAX(id) FROM events WHERE tenant = ? AND kind IN ('step_saved', 'step_result')"
            "   AND json_extract(detail, '$.action') != 'opt-out' GROUP BY ndr_id)",
            (tenant,),
        ).fetchall()
        saved = connection.execute("SELECT idempotency_key, status FROM outbox WHERE tenant = ?", (tenant,)).fetchall()
    status = {write["idempotency_key"]: write["status"] for write in saved}
    last_write = {write["ndr_id"]: {**dict(write), **json.loads(write["detail"])} for write in last_writes}
    plans = {}  # failed delivery -> each set of writes a customer said yes to, oldest first
    for yes in yeses:
        plans.setdefault(yes["ndr_id"], []).append(json.loads(yes["detail"])["writes"])

    def actions_done(ndr_id: str) -> list[str] | None:
        """The actions that resolved this delivery. None if it is not resolved."""
        if ndr_id not in plans:
            last = last_write.get(ndr_id)
            confirmed = last and last["kind"] == "step_result" and last["result"] == "done"
            return [last["action"]] if confirmed else None
        for plan in reversed(plans[ndr_id]):
            if all(status.get(outbox.idempotency_key(tenant, ndr_id, action, body)) == "done" for action, body in plan):
                return [action for action, body in plan]
        return None

    resolved = [delivery for delivery in deliveries if actions_done(delivery["ndr_id"])]
    rescued = [delivery for delivery in resolved if "rto" not in actions_done(delivery["ndr_id"])]
    minutes = [_minutes_between(delivery["opened_at"], last_write[delivery["ndr_id"]]["at"]) for delivery in resolved]
    return {
        "contacted": len(deliveries),
        "resolved": len(resolved),
        "rescued": len(rescued),
        "rescued_percent": round(100 * len(rescued) / len(deliveries)) if deliveries else None,
        "minutes_to_resolve": median(minutes) if minutes else None,
    }


def _chat(row) -> dict:
    """A row of the conversations table, with the customer's name pulled out of the list of names."""
    names = json.loads(row["names"])
    return {**dict(row), "customer": names[0] if names else ""}


def _minutes_between(earlier: str, later: str) -> float:
    return (datetime.fromisoformat(later) - datetime.fromisoformat(earlier)).total_seconds() / 60
