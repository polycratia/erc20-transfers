"""The queue an account's nonces form, read from the two counts a node reports.

The numbers here are small on purpose: what matters is which count a nonce
comes from, how many transactions sit between them, and that a run of nonces
handed out for a multi-step send is consecutive.
"""

import pytest

from erc20_transfers import (
    ACCOUNT_SLOTS,
    NONCE_MAX,
    NonceGap,
    NoncePlan,
    TooManyInFlight,
    plan_nonces,
)


def test_an_idle_account_signs_the_count_it_reports():
    plan = plan_nonces(latest=7, pending=7)

    assert plan.next == 7
    assert plan.in_flight == 0
    assert not plan.waiting
    assert plan.blocking_nonce is None
    assert plan.free_slots == ACCOUNT_SLOTS
    assert "nothing from this account is waiting" in plan.explain()


def test_the_pending_count_is_the_mined_one_plus_what_the_pool_holds():
    plan = plan_nonces(latest=7, pending=10)

    assert plan.next == 10
    assert plan.in_flight == 3
    assert plan.waiting
    assert plan.free_slots == ACCOUNT_SLOTS - 3


def test_the_queue_moves_at_its_oldest_nonce_not_its_newest():
    plan = plan_nonces(latest=7, pending=10)

    assert plan.blocking_nonce == 7
    assert plan.blocking_nonce != plan.next
    assert "replacing nonce 7" in plan.explain()
    assert "3 transactions are waiting" in plan.explain()
    assert "one transaction is waiting" in plan_nonces(latest=7, pending=8).explain()


def test_a_multi_step_send_takes_consecutive_nonces():
    plan = plan_nonces(latest=7, pending=7)

    assert plan.allocate(3) == (7, 8, 9)
    assert plan.allocate(1) == (7,)
    assert plan.allocate(0) == ()
    assert plan_nonces(latest=7, pending=9).allocate(2) == (9, 10)


def test_more_than_the_pool_keeps_for_one_account_is_refused():
    plan = plan_nonces(latest=0, pending=0)

    assert plan.allocate(ACCOUNT_SLOTS) == tuple(range(ACCOUNT_SLOTS))
    with pytest.raises(TooManyInFlight):
        plan.allocate(ACCOUNT_SLOTS + 1)

    deep = plan_nonces(latest=0, pending=ACCOUNT_SLOTS)

    assert deep.free_slots == 0
    with pytest.raises(TooManyInFlight) as raised:
        deep.allocate(1)
    assert raised.value.free_slots == 0
    assert raised.value.in_flight == ACCOUNT_SLOTS
    assert str(ACCOUNT_SLOTS) in str(raised.value)


def test_a_pending_count_under_the_mined_one_cannot_happen():
    with pytest.raises(NonceGap):
        plan_nonces(latest=10, pending=9)
    with pytest.raises(NonceGap):
        NoncePlan(latest=1, pending=0)


def test_counts_and_runs_are_validated():
    with pytest.raises(ValueError):
        plan_nonces(latest=-1, pending=0)
    with pytest.raises(ValueError):
        plan_nonces(latest=0, pending=NONCE_MAX + 1)
    with pytest.raises(TypeError):
        plan_nonces(latest=True, pending=1)
    with pytest.raises(TypeError):
        plan_nonces(latest=0, pending=1.0)

    plan = plan_nonces(latest=0, pending=0)

    with pytest.raises(TypeError):
        plan.allocate(True)
    with pytest.raises(ValueError):
        plan.allocate(-1)


def test_a_run_cannot_pass_the_nonce_a_transaction_can_carry():
    plan = plan_nonces(latest=NONCE_MAX, pending=NONCE_MAX)

    assert plan.next == NONCE_MAX
    assert plan.allocate(1) == (NONCE_MAX,)
    with pytest.raises(ValueError):
        plan.allocate(2)
