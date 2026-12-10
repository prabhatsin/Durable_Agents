"""Seeds data/shop.db with fake customers, orders, shipments and open tickets.

Usage: python -m resolve.seed
"""

import random
from datetime import datetime, timedelta

from faker import Faker

from resolve.db import DB_PATH, get_connection, init_schema

SEED = 42
NUM_CUSTOMERS = 50
NUM_ORDERS = 200
NUM_TICKETS = 10

PRODUCTS = [
    ("Wireless Earbuds", 2499.0), ("Running Shoes", 3999.0), ("Coffee Maker", 5499.0),
    ("Backpack", 1799.0), ("Smart Watch", 8999.0), ("Desk Lamp", 1299.0),
    ("Bluetooth Speaker", 3499.0), ("Yoga Mat", 899.0), ("Mechanical Keyboard", 6499.0),
    ("Water Bottle", 599.0), ("Air Fryer", 7499.0), ("Phone Case", 499.0),
]
CARRIERS = ["Delhivery", "BlueDart", "Ecom Express", "DTDC"]
SHIPMENT_STATUS_WEIGHTS = {"delivered": 0.7, "delayed": 0.12, "lost": 0.08, "damaged": 0.10}

# Complaint templates per shipment status. Some are deliberately unjustified
# (e.g. claiming "never arrived" when the shipment shows delivered) so the
# agent has to investigate rather than refund blindly.
COMPLAINTS = {
    "lost": [
        "My order {order_id} never arrived. Tracking hasn't updated in over a week. I want my money back.",
        "Where is my {product}? It's been ages and the courier says they can't find it.",
    ],
    "damaged": [
        "The {product} from order {order_id} arrived smashed. The box was crushed. Please refund.",
        "Received my {product} today but it's broken and doesn't work at all.",
    ],
    "delayed": [
        "Order {order_id} is way past the expected delivery date. What's going on?",
        "My {product} was supposed to arrive days ago. I'm really frustrated with the delay.",
    ],
    "delivered": [
        "I never received order {order_id}. I want a full refund immediately.",
        "I changed my mind about the {product}, can I get a refund?",
    ],
}


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def seed(db_path=DB_PATH) -> None:
    fake = Faker("en_IN")
    Faker.seed(SEED)
    rng = random.Random(SEED)
    now = datetime(2026, 12, 1, 12, 0, 0)

    if db_path.exists():
        db_path.unlink()
    conn = get_connection(db_path)
    init_schema(conn)

    with conn:
        customer_ids = []
        for cid in range(1, NUM_CUSTOMERS + 1):
            conn.execute(
                "INSERT INTO customers (id, name, email, created_at) VALUES (?, ?, ?, ?)",
                (cid, fake.name(), f"customer{cid}@{fake.free_email_domain()}",
                 _iso(now - timedelta(days=rng.randint(60, 900)))),
            )
            customer_ids.append(cid)

        orders = []
        for n in range(1, NUM_ORDERS + 1):
            order_id = f"O-{5000 + n}"
            product, base_price = rng.choice(PRODUCTS)
            amount = round(base_price * rng.choice([1, 1, 1, 2]), 2)
            created = now - timedelta(days=rng.randint(3, 120), hours=rng.randint(0, 23))
            customer_id = rng.choice(customer_ids)
            conn.execute(
                "INSERT INTO orders (id, customer_id, product, amount, payment_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (order_id, customer_id, product, amount,
                 f"pay_{fake.bothify('??????##########', letters='ABCDEFGHJKLMNPQRSTUVWXYZ')}",
                 _iso(created)),
            )

            status = rng.choices(list(SHIPMENT_STATUS_WEIGHTS), weights=SHIPMENT_STATUS_WEIGHTS.values())[0]
            shipped = created + timedelta(days=1)
            expected = shipped + timedelta(days=rng.randint(3, 7))
            delivered = expected - timedelta(days=rng.randint(0, 2)) if status in ("delivered", "damaged") else None
            conn.execute(
                "INSERT INTO shipments (order_id, carrier, tracking_no, status, shipped_at, expected_at, delivered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (order_id, rng.choice(CARRIERS), fake.bothify("TRK##########"), status,
                 _iso(shipped), _iso(expected), _iso(delivered) if delivered else None),
            )
            orders.append({"id": order_id, "product": product, "status": status, "created": created})

        # A few historical refunds so customer history is non-trivial.
        for order in rng.sample([o for o in orders if o["status"] != "delivered"], 8):
            row = conn.execute("SELECT amount, payment_id FROM orders WHERE id = ?", (order["id"],)).fetchone()
            conn.execute(
                "INSERT INTO refunds (order_id, payment_id, amount, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                (order["id"], row["payment_id"], row["amount"], f"Historical refund: shipment {order['status']}",
                 _iso(order["created"] + timedelta(days=10))),
            )

        # Open tickets: spread across shipment statuses, skipping already-refunded orders.
        refunded = {r["order_id"] for r in conn.execute("SELECT order_id FROM refunds")}
        candidates = [o for o in orders if o["id"] not in refunded]
        picks = []
        for status, count in (("lost", 3), ("damaged", 3), ("delayed", 2), ("delivered", 2)):
            pool = [o for o in candidates if o["status"] == status and o not in picks]
            picks.extend(rng.sample(pool, min(count, len(pool))))
        for i, order in enumerate(picks[:NUM_TICKETS]):
            complaint = rng.choice(COMPLAINTS[order["status"]]).format(order_id=order["id"], product=order["product"])
            conn.execute(
                "INSERT INTO tickets (id, order_id, complaint, status, created_at) VALUES (?, ?, ?, 'open', ?)",
                (f"T-{1001 + i}", order["id"], complaint, _iso(now - timedelta(hours=rng.randint(1, 48)))),
            )

    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("customers", "orders", "shipments", "tickets", "refunds", "emails_sent")}
    conn.close()
    print(f"Seeded {db_path}")
    for table, count in counts.items():
        print(f"  {table:<12} {count}")


if __name__ == "__main__":
    seed()
