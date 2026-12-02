"""Public Python interface to the Mizume Arrow cents component."""
from ._mizume_arrow_cents import MAX_BATCH, aggregate as _aggregate
from ._report import ZoneTotal, totals

__all__ = ["MAX_BATCH", "ZoneTotal", "aggregate"]


def aggregate(batches):
    """Return tuples of zone totals after consuming equally sized Arrow array pairs."""
    return tuple(totals(_aggregate(batches)))
