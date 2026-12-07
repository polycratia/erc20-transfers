"""Replacing a transaction that was broadcast and did not land.

A transaction in the mempool is not a transaction that happened. It waits at
the price it named, and a base fee that climbed past that price leaves it
waiting - with the nonce it holds in front of everything queued behind it.
Nothing can be sent around it: the next transaction from that account carries
the next nonce, and the chain spends nonces in order.

What clears it is the same nonce again at a higher price. A pool will not take
that replacement at any price, though: geth's `txpool.pricebump` defaults to
10, so `maxFeePerGas` and `maxPriorityFeePerGas` must each reach the old value
raised by 10%. Short of that on either field the replacement is dropped as
underpriced, the original keeps the nonce, and nothing changed except the
sender's belief that it did. Raising the cap and leaving the tip where it was
is the usual way to arrive there, so both fields are bumped together here and
checked against the rule before the transaction goes back out.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final

from erc20_transfers.abi import UINT256_MAX
from erc20_transfers.gas import Eip1559Fees
from erc20_transfers.transaction import TRANSACTION_TYPE

__all__ = [
    "DEFAULT_REPLACEMENT_BUMP_BPS",
    "MAX_REPLACEMENT_BUMP_BPS",
    "MIN_REPLACEMENT_BUMP_BPS",
    "UnderpricedReplacement",
    "bump_fees",
    "replace_transaction",
    "replacement_threshold",
]

_BPS_PER_UNIT: Final = 10_000
_GWEI_DECIMALS: Final = 9

# geth's txpool.pricebump, which the other clients match: 10% on both fee
# fields, or the pool keeps the transaction it already has.
MIN_REPLACEMENT_BUMP_BPS: Final = 1_000

# A little over the minimum, so the replacement clears the rule rather than
# landing exactly on it.
DEFAULT_REPLACEMENT_BUMP_BPS: Final = 1_250

# An elevenfold price is not a bump; past this the number is a mistake.
MAX_REPLACEMENT_BUMP_BPS: Final = 100_000

# A replacement repeats the whole transaction, so all of it has to be there.
_TRANSACTION_FIELDS: Final = (
    "type",
    "chainId",
    "nonce",
    "to",
    "value",
    "data",
    "gas",
    "maxFeePerGas",
    "maxPriorityFeePerGas",
)


def _uint(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    if value < 0:
        raise ValueError(f"{name} must not be negative, got {value}")
    if value > UINT256_MAX:
        raise ValueError(f"{name} exceeds uint256 range: {value}")

    return value


def _gwei_text(value: int) -> str:
    return f"{Decimal(value).scaleb(-_GWEI_DECIMALS).normalize():f}"


def _raised_by(value: int, bps: int) -> int:
    return value + (value * bps + _BPS_PER_UNIT - 1) // _BPS_PER_UNIT


def replacement_threshold(previous: int) -> int:
    """The lowest a replacement may name for a fee field the stuck one set.

    This is the pool's own arithmetic rather than a margin of ours: the
    previous value raised by `MIN_REPLACEMENT_BUMP_BPS` and floored. Both
    `maxFeePerGas` and `maxPriorityFeePerGas` have to reach their own
    threshold; one of the two falling short is enough for the replacement to
    be refused.
    """
    value = _uint(previous, "previous")

    return value * (_BPS_PER_UNIT + MIN_REPLACEMENT_BUMP_BPS) // _BPS_PER_UNIT


class UnderpricedReplacement(ValueError):
    """Raised instead of broadcasting a replacement a pool would drop."""

    def __init__(
        self, message: str, *, field: str, previous: int, offered: int
    ) -> None:
        super().__init__(message)
        self.field = field
        self.previous = previous
        self.offered = offered

    @property
    def threshold(self) -> int:
        """What `field` had to reach for the replacement to be accepted."""
        return replacement_threshold(self.previous)


def bump_fees(
    previous: Eip1559Fees,
    *,
    bps: int = DEFAULT_REPLACEMENT_BUMP_BPS,
    max_fee_ceiling: int | None = None,
) -> Eip1559Fees:
    """Raise both fee fields of `previous` by `bps`, high enough to replace it.

    `previous` is what the waiting transaction was priced with. Its ceiling
    carries over unless `max_fee_ceiling` gives a new one, which is usually
    what has to change: fees the ceiling already bound cannot be bumped
    underneath it, and a ceiling that cannot reach the threshold raises
    `UnderpricedReplacement` instead of returning a price the pool refuses.

    The bump answers the pool's price rule, not a base fee that moved while
    the transaction waited. When it has moved far, price the replacement with
    `estimate_fees` against the new base fee and hand that to
    `replace_transaction`, which checks it against the rule just the same.
    """
    if not isinstance(previous, Eip1559Fees):
        raise TypeError(
            f"previous must be an Eip1559Fees, got {type(previous).__name__}; it is "
            f"what the transaction being replaced was priced with"
        )

    bump = _uint(bps, "bps")
    if bump < MIN_REPLACEMENT_BUMP_BPS or bump > MAX_REPLACEMENT_BUMP_BPS:
        raise ValueError(
            f"bps must be between {MIN_REPLACEMENT_BUMP_BPS} and "
            f"{MAX_REPLACEMENT_BUMP_BPS}, got {bump}; anything under "
            f"{MIN_REPLACEMENT_BUMP_BPS // 100}% is dropped as underpriced and the "
            f"nonce stays where it is"
        )

    ceiling = (
        previous.max_fee_ceiling
        if max_fee_ceiling is None
        else _uint(max_fee_ceiling, "max_fee_ceiling")
    )

    uncapped = _raised_by(previous.max_fee_per_gas, bump)
    if uncapped > UINT256_MAX:
        raise ValueError(f"maxFeePerGas exceeds uint256 range: {uncapped}")

    max_fee = min(uncapped, ceiling)
    max_fee_floor = replacement_threshold(previous.max_fee_per_gas)
    if max_fee < max_fee_floor:
        raise UnderpricedReplacement(
            f"replacing a transaction that pays up to "
            f"{_gwei_text(previous.max_fee_per_gas)} gwei takes at least "
            f"{_gwei_text(max_fee_floor)} gwei, which a ceiling of "
            f"{_gwei_text(ceiling)} gwei does not reach; a replacement trimmed to "
            f"that ceiling is dropped as underpriced and the original keeps the nonce",
            field="maxFeePerGas",
            previous=previous.max_fee_per_gas,
            offered=max_fee,
        )

    tip = min(
        _raised_by(previous.max_priority_fee_per_gas, bump),
        max_fee - previous.base_fee_per_gas,
    )
    tip_floor = replacement_threshold(previous.max_priority_fee_per_gas)
    if tip < tip_floor:
        raise UnderpricedReplacement(
            f"a ceiling of {_gwei_text(ceiling)} gwei leaves {_gwei_text(tip)} gwei "
            f"for the tip, under the {_gwei_text(tip_floor)} gwei a transaction "
            f"tipping {_gwei_text(previous.max_priority_fee_per_gas)} gwei has to be "
            f"beaten by; the cap alone is not what the pool compares",
            field="maxPriorityFeePerGas",
            previous=previous.max_priority_fee_per_gas,
            offered=tip,
        )

    return Eip1559Fees(
        base_fee_per_gas=previous.base_fee_per_gas,
        max_fee_per_gas=max_fee,
        max_priority_fee_per_gas=tip,
        max_fee_ceiling=ceiling,
        uncapped_max_fee_per_gas=uncapped,
    )


def replace_transaction(
    transaction: Mapping[str, Any], *, fees: Eip1559Fees
) -> dict[str, Any]:
    """The same transaction at `fees`, for a send that is still waiting.

    Everything the original named is carried over - the nonce above all, since
    a replacement that spends a different one is a second transaction and
    leaves the first in the pool. Only the two fee fields change, and they are
    checked against `replacement_threshold` first: fees that do not beat what
    the transaction already pays, on both fields, raise
    `UnderpricedReplacement` here rather than at the node.
    """
    if not isinstance(transaction, Mapping):
        raise TypeError(
            f"transaction must be a mapping, got {type(transaction).__name__}; "
            f"build_token_transaction returns one"
        )
    if not isinstance(fees, Eip1559Fees):
        raise TypeError(
            f"fees must be an Eip1559Fees, got {type(fees).__name__}; bump_fees and "
            f"estimate_fees both return one"
        )

    missing = [field for field in _TRANSACTION_FIELDS if field not in transaction]
    if missing:
        raise ValueError(
            f"transaction is missing {', '.join(missing)}; a replacement is the same "
            f"transaction at a higher price, so every field it carried is needed"
        )
    if transaction["type"] != TRANSACTION_TYPE:
        raise ValueError(
            f"transaction must be type {TRANSACTION_TYPE}, got "
            f"{transaction['type']!r}; the two fee fields a replacement raises only "
            f"mean something under that envelope"
        )

    for field, offered in (
        ("maxFeePerGas", fees.max_fee_per_gas),
        ("maxPriorityFeePerGas", fees.max_priority_fee_per_gas),
    ):
        previous = _uint(transaction[field], field)
        threshold = replacement_threshold(previous)
        if offered < threshold:
            raise UnderpricedReplacement(
                f"a replacement naming {_gwei_text(offered)} gwei for {field} does "
                f"not reach the {_gwei_text(threshold)} gwei demanded against the "
                f"{_gwei_text(previous)} gwei the transaction already pays; both fee "
                f"fields have to be raised by {MIN_REPLACEMENT_BUMP_BPS // 100}% or "
                f"the pool keeps the transaction it has, nonce and all",
                field=field,
                previous=previous,
                offered=offered,
            )

    return {**transaction, **fees.as_transaction_fields()}
