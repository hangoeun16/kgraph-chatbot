"""Collision-safe sortable keys for narrative timeline events.

Keys are zero-padded decimal integers, so ordinary string ordering is the
same as numeric ordering in Neo4j.  Appends reserve a large integer gap and
inserts use the exact midpoint of adjacent keys.  When a gap is exhausted,
all keys for that story are reassigned at the original spacing inside the
same write transaction.  Rebalancing preserves event IDs and relative order.

This deliberately avoids floating point ranks.  With a 10**30 step, one gap
supports roughly one hundred repeated midpoint insertions before rebalance.
"""

ORDER_KEY_WIDTH = 64
ORDER_KEY_STEP = 10**30
ORDER_KEY_MAX = 10**ORDER_KEY_WIDTH - 1


class OrderKeySpaceExhausted(RuntimeError):
    """The fixed-width order-key space cannot represent another event."""


def encode_order_key(value: int) -> str:
    """Encode a positive integer as a lexicographically sortable key."""
    if value <= 0 or value > ORDER_KEY_MAX:
        raise OrderKeySpaceExhausted(
            f"order-key value must be between 1 and {ORDER_KEY_MAX}"
        )
    return f"{value:0{ORDER_KEY_WIDTH}d}"


def decode_order_key(key: str) -> int:
    """Validate and decode an order key."""
    if len(key) != ORDER_KEY_WIDTH or not key.isdecimal():
        raise ValueError(f"invalid timeline order key: {key!r}")
    value = int(key)
    if value <= 0:
        raise ValueError(f"invalid timeline order key: {key!r}")
    return value


def append_order_key(last_key: str | None) -> str | None:
    """Return the next append key, or ``None`` when rebalance is required."""
    value = decode_order_key(last_key) if last_key else 0
    candidate = value + ORDER_KEY_STEP
    return encode_order_key(candidate) if candidate <= ORDER_KEY_MAX else None


def midpoint_order_key(
    lower_key: str | None, upper_key: str | None
) -> str | None:
    """Return an exact key between two bounds, or ``None`` if no gap remains."""
    lower = decode_order_key(lower_key) if lower_key else 0
    upper = decode_order_key(upper_key) if upper_key else ORDER_KEY_MAX
    if lower >= upper:
        raise ValueError("timeline insertion bounds are not in chronological order")
    if upper - lower <= 1:
        return None
    return encode_order_key(lower + (upper - lower) // 2)


def rebalanced_order_keys(count: int) -> list[str]:
    """Return evenly spaced keys for ``count`` events in their existing order."""
    if count < 0 or count * ORDER_KEY_STEP > ORDER_KEY_MAX:
        raise OrderKeySpaceExhausted("timeline is too large for the order-key space")
    return [encode_order_key((index + 1) * ORDER_KEY_STEP) for index in range(count)]
