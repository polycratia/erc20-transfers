"""The nonce a transaction spends, read off the two counts a node reports.

An account's transactions are mined in nonce order and with no gaps: nonce 8
cannot be mined while nonce 7 is unmined, whatever either of them pays. The
nonce is therefore not a detail of one transaction but the account's whole
queue, and the two counts a node reports over it mean different things.
`eth_getTransactionCount(address, "latest")` counts what has been mined;
`"pending"` counts that plus what the pool is holding for the account.

Signing against "latest" while something is still in flight reuses a nonce
that is already claimed - a replacement nobody meant to make, which either
displaces the earlier transaction or is dropped as underpriced. Signing
against "pending" is the normal choice, and the one thing it cannot do is get
ahead of a transaction that is stuck, since everything queued behind the stuck
nonce waits with it. The gap between the counts is what that queue looks like
from outside, and the nonce to replace is the mined count itself: the first
nonce the chain has not spent.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "ACCOUNT_SLOTS",
    "NONCE_MAX",
    "NonceGap",
    "NoncePlan",
    "TooManyInFlight",
    "plan_nonces",
]

# EIP-2681 caps an account nonce at 2**64 - 1, so no transaction can carry a
# larger one.
NONCE_MAX: Final = 2**64 - 1

# geth's txpool.accountslots: the executable slots a pool guarantees one
# account. Past them a transaction is only held while the pool has room.
ACCOUNT_SLOTS: Final = 16


class NonceGap(ValueError):
    """Raised for a pending count below the mined one, which cannot happen."""


class TooManyInFlight(RuntimeError):
    """Raised for a run of nonces longer than the pool keeps for one account."""

    def __init__(self, *, requested: int, in_flight: int, free_slots: int) -> None:
        super().__init__(
            f"{requested} more transactions on top of the {in_flight} already "
            f"waiting would pass the {ACCOUNT_SLOTS} executable slots a pool keeps "
            f"for one account, of which {free_slots} are free; a transaction past "
            f"them is held only while the pool has room, and the nonce it spends is "
            f"never mined once it is dropped"
        )
        self.requested = requested
        self.in_flight = in_flight
        self.free_slots = free_slots


def _count(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    if value < 0:
        raise ValueError(f"{name} must not be negative, got {value}")
    if value > NONCE_MAX:
        raise ValueError(f"{name} exceeds the nonce range of {NONCE_MAX}: {value}")

    return value


@dataclass(frozen=True, slots=True)
class NoncePlan:
    """What the account has spent and what it still owes, as nonces to sign."""

    latest: int
    pending: int

    def __post_init__(self) -> None:
        _count(self.latest, "latest")
        _count(self.pending, "pending")
        if self.pending < self.latest:
            raise NonceGap(
                f"a pending count of {self.pending} is below the mined count of "
                f"{self.latest}; pending counts the mined transactions as well, so "
                f"the two reads are not of the same account or not of the same node"
            )

    @property
    def next(self) -> int:
        """The first nonce nothing has claimed yet, and so the one to sign."""
        return self.pending

    @property
    def in_flight(self) -> int:
        """How many of this account's transactions the pool is still holding."""
        return self.pending - self.latest

    @property
    def waiting(self) -> bool:
        return self.in_flight > 0

    @property
    def blocking_nonce(self) -> int | None:
        """The oldest unmined nonce, which everything queued waits behind.

        `None` when nothing is in flight. This is the nonce a replacement has
        to spend to move the queue; a higher one is a transaction added to the
        back of it.
        """
        return self.latest if self.waiting else None

    @property
    def free_slots(self) -> int:
        """How many more transactions the pool will hold for this account."""
        return max(ACCOUNT_SLOTS - self.in_flight, 0)

    def allocate(self, count: int) -> tuple[int, ...]:
        """The next `count` nonces, in the order the transactions must be sent.

        An approval that goes through zero and the `transferFrom` after it take
        three; an approval plan with no steps takes none, so a count of 0 is an
        empty tuple rather than an error.
        """
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError(f"count must be an int, got {type(count).__name__}")
        if count < 0:
            raise ValueError(f"count must not be negative, got {count}")
        if count > self.free_slots:
            raise TooManyInFlight(
                requested=count, in_flight=self.in_flight, free_slots=self.free_slots
            )
        if count and self.next + count - 1 > NONCE_MAX:
            raise ValueError(
                f"nonce {self.next + count - 1} is past the {NONCE_MAX} a "
                f"transaction can carry"
            )

        return tuple(range(self.next, self.next + count))

    def explain(self) -> str:
        """Say in one sentence which nonce is next, and what it waits for."""
        if not self.waiting:
            return (
                f"nonce {self.next} is next and nothing from this account is "
                f"waiting; the chain has mined {self.latest} transactions from it "
                f"and the pool holds none"
            )

        held = (
            "one transaction is waiting"
            if self.in_flight == 1
            else f"{self.in_flight} transactions are waiting"
        )

        return (
            f"{held} from nonce {self.blocking_nonce} up, so nonce {self.next} is "
            f"next and cannot be mined before them; replacing nonce "
            f"{self.blocking_nonce} is what moves the queue"
        )


def plan_nonces(*, latest: int, pending: int) -> NoncePlan:
    """Read the account's queue from both transaction counts.

    `latest` is `eth_getTransactionCount(address, "latest")` and `pending` the
    same call at `"pending"`. Both are taken because either alone hides
    something: the mined count does not know about transactions in the pool,
    and the pending count does not say how many of them there are.
    """
    return NoncePlan(latest=latest, pending=pending)
