"""Agent tools: plain Python functions over the mock shop, plus their JSON schemas.

Every tool takes an explicit sqlite3 connection as its first argument and returns
a JSON-serialisable dict. Errors are returned as {"error": "..."} rather than
raised, so the model can see them and recover.
"""

import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable

REFUND_POLICY = """\
Resolve Shop — Refund Policy (v1)

1. LOST shipments: full refund of the order amount.
2. DAMAGED shipments: full refund of the order amount. The complaint must describe the damage.
3. DELAYED shipments: no refund while the shipment is still in transit. Apologise and share
   the expected delivery date. If the shipment is more than 14 days past its expected date,
   a goodwill refund of 10% of the order amount may be issued.
4. DELIVERED shipments: no refund for "not received" claims when the carrier shows the order
   as delivered — ask the customer to check with neighbours/building security and reply
   within 7 days. Change-of-mind requests are not refundable.
5. Never refund more than the order amount minus any amount already refunded for that order.
6. Customers with 3 or more refunds in the last 180 days must not be auto-refunded; explain
   that the case has been escalated to a human reviewer.
7. Every resolution must include an email to the customer explaining the outcome.
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def get_ticket(conn: sqlite3.Connection, ticket_id: str) -> dict[str, Any]:
    ticket = _row(conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone())
    return ticket or {"error": f"Ticket {ticket_id} not found"}


def get_order(conn: sqlite3.Connection, order_id: str) -> dict[str, Any]:
    order = _row(conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone())
    return order or {"error": f"Order {order_id} not found"}


def get_shipment(conn: sqlite3.Connection, order_id: str) -> dict[str, Any]:
    shipment = _row(conn.execute("SELECT * FROM shipments WHERE order_id = ?", (order_id,)).fetchone())
    return shipment or {"error": f"No shipment found for order {order_id}"}


def get_customer_history(conn: sqlite3.Connection, customer_id: int) -> dict[str, Any]:
    customer = _row(conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone())
    if customer is None:
        return {"error": f"Customer {customer_id} not found"}
    orders = conn.execute(
        "SELECT o.id, o.product, o.amount, o.created_at, s.status AS shipment_status "
        "FROM orders o LEFT JOIN shipments s ON s.order_id = o.id "
        "WHERE o.customer_id = ? ORDER BY o.created_at DESC",
        (customer_id,),
    ).fetchall()
    refunds = conn.execute(
        "SELECT r.order_id, r.amount, r.reason, r.created_at FROM refunds r "
        "JOIN orders o ON o.id = r.order_id WHERE o.customer_id = ? ORDER BY r.created_at DESC",
        (customer_id,),
    ).fetchall()
    return {
        "customer": customer,
        "orders": [dict(r) for r in orders],
        "refunds": [dict(r) for r in refunds],
    }


def get_refund_policy(conn: sqlite3.Connection) -> dict[str, Any]:
    return {"policy": REFUND_POLICY}


def issue_refund(conn: sqlite3.Connection, order_id: str, amount: float, reason: str) -> dict[str, Any]:
    """MOCK refund: records a row in the refunds table (no real payment call)."""
    order = conn.execute("SELECT amount, payment_id FROM orders WHERE id = ?", (order_id,)).fetchone()
    if order is None:
        return {"error": f"Order {order_id} not found"}
    if amount <= 0:
        return {"error": "Refund amount must be positive"}
    already = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM refunds WHERE order_id = ?", (order_id,)
    ).fetchone()[0]
    remaining = round(order["amount"] - already, 2)
    if amount > remaining:
        return {"error": f"Refund {amount} exceeds refundable balance {remaining} for order {order_id}"}
    with conn:
        cur = conn.execute(
            "INSERT INTO refunds (order_id, payment_id, amount, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (order_id, order["payment_id"], amount, reason, _now()),
        )
    return {"refund_id": cur.lastrowid, "order_id": order_id, "payment_id": order["payment_id"],
            "amount": amount, "status": "processed"}


def send_email(conn: sqlite3.Connection, customer_id: int, subject: str, body: str) -> dict[str, Any]:
    """MOCK email: records a row in the emails_sent table (nothing is actually sent)."""
    customer = conn.execute("SELECT email FROM customers WHERE id = ?", (customer_id,)).fetchone()
    if customer is None:
        return {"error": f"Customer {customer_id} not found"}
    with conn:
        cur = conn.execute(
            "INSERT INTO emails_sent (customer_id, to_email, subject, body, sent_at) VALUES (?, ?, ?, ?, ?)",
            (customer_id, customer["email"], subject, body, _now()),
        )
    return {"email_id": cur.lastrowid, "to": customer["email"], "status": "sent"}


def close_ticket(conn: sqlite3.Connection, ticket_id: str, resolution: str) -> dict[str, Any]:
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if ticket is None:
        return {"error": f"Ticket {ticket_id} not found"}
    if ticket["status"] == "closed":
        return {"error": f"Ticket {ticket_id} is already closed"}
    with conn:
        conn.execute(
            "UPDATE tickets SET status = 'closed', resolution = ?, closed_at = ? WHERE id = ?",
            (resolution, _now(), ticket_id),
        )
    return {"ticket_id": ticket_id, "status": "closed"}


TOOL_FUNCTIONS: dict[str, Callable[..., dict[str, Any]]] = {
    "get_ticket": get_ticket,
    "get_order": get_order,
    "get_shipment": get_shipment,
    "get_customer_history": get_customer_history,
    "get_refund_policy": get_refund_policy,
    "issue_refund": issue_refund,
    "send_email": send_email,
    "close_ticket": close_ticket,
}


def _obj(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


_STR = {"type": "string"}

# Provider-agnostic JSON schemas, one per tool.
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_ticket",
        "description": "Fetch a support ticket (order_id, complaint text, status).",
        "parameters": _obj({"ticket_id": {**_STR, "description": "Ticket id, e.g. T-1001"}}, ["ticket_id"]),
    },
    {
        "name": "get_order",
        "description": "Fetch an order (customer_id, product, amount, payment_id, created_at).",
        "parameters": _obj({"order_id": {**_STR, "description": "Order id, e.g. O-5001"}}, ["order_id"]),
    },
    {
        "name": "get_shipment",
        "description": "Fetch the shipment for an order: carrier, status (delivered/delayed/lost/damaged), "
                       "shipped/expected/delivered timestamps.",
        "parameters": _obj({"order_id": _STR}, ["order_id"]),
    },
    {
        "name": "get_customer_history",
        "description": "Fetch a customer's profile, past orders and past refunds.",
        "parameters": _obj({"customer_id": {"type": "integer"}}, ["customer_id"]),
    },
    {
        "name": "get_refund_policy",
        "description": "Return the shop's refund policy. Always consult before deciding on a refund.",
        "parameters": _obj({}, []),
    },
    {
        "name": "issue_refund",
        "description": "Issue a refund to the order's original payment method. Only call when the policy justifies it.",
        "parameters": _obj(
            {
                "order_id": _STR,
                "amount": {"type": "number", "description": "Refund amount in INR"},
                "reason": {**_STR, "description": "Short justification referencing the policy"},
            },
            ["order_id", "amount", "reason"],
        ),
    },
    {
        "name": "send_email",
        "description": "Send an email to the customer explaining the outcome.",
        "parameters": _obj(
            {"customer_id": {"type": "integer"}, "subject": _STR, "body": _STR},
            ["customer_id", "subject", "body"],
        ),
    },
    {
        "name": "close_ticket",
        "description": "Close the ticket with a short internal resolution summary. Call last.",
        "parameters": _obj({"ticket_id": _STR, "resolution": _STR}, ["ticket_id", "resolution"]),
    },
]
