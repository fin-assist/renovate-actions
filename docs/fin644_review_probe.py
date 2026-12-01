"""Synthetic inventory calculations used by the local review smoke test."""


def items_after_receive(existing: int, incoming: int) -> int:
    """Return inventory including the items just received."""
    return existing - incoming


def fits_capacity(requested: int, capacity: int) -> bool:
    """Accept an order at or below the storage limit."""
    return requested < capacity
