"""The second send of a transaction that is still waiting, priced to replace it.

A replacement is the same nonce again, and a pool takes it only at a price
that clears the bump its client demands - on both fee fields, not one. So the
parts are taken on their own here: the bump, the ceiling that cannot hold it,
and the fields a replacement has to carry over untouched.
"""

import pytest

from erc20_transfers import (
    MAX_REPLACEMENT_BUMP_BPS,
    MIN_REPLACEMENT_BUMP_BPS,
    Eip1559Fees,
    UnderpricedReplacement,
    build_token_transaction,
    bump_fees,
    encode_transfer,
    estimate_fees,
    gas_with_margin,
    gwei,
    replace_transaction,
    replacement_threshold,
)

BOB = "0x2222222222222222222222222222222222222222"
USDT = "0xdAC17F958D2ee523a2206206994597C13D831ec7"

DATA = encode_transfer(to=BOB, amount=1_500_000)

PENDING = estimate_fees(
    base_fee_per_gas=gwei(24),
    priority_fee_per_gas=gwei(1),
    max_fee_ceiling=gwei(60),
)
# Two blocks of headroom over a 24 gwei base fee, plus the 1 gwei tip.
MAX_FEE = 31_375_000_000
TIP = 1_000_000_000


def transaction(fees=PENDING, **overrides):
    built = build_token_transaction(
        chain_id=1,
        nonce=7,
        token=USDT,
        data=DATA,
        fees=fees,
        gas_limit=gas_with_margin(65_000),
    )

    return built | overrides


def test_the_waiting_transaction_is_priced_where_the_vectors_say():
    assert (PENDING.max_fee_per_gas, PENDING.max_priority_fee_per_gas) == (MAX_FEE, TIP)


def test_the_threshold_is_the_pools_own_arithmetic():
    assert replacement_threshold(100) == 110
    assert replacement_threshold(0) == 0
    assert replacement_threshold(9) == 9  # floored, the way the pool floors it
    assert replacement_threshold(MAX_FEE) == 34_512_500_000

    with pytest.raises(ValueError):
        replacement_threshold(-1)
    with pytest.raises(TypeError):
        replacement_threshold(True)


def test_a_bump_raises_both_fee_fields_past_their_thresholds():
    bumped = bump_fees(PENDING)

    assert bumped.max_fee_per_gas == 35_296_875_000
    assert bumped.max_priority_fee_per_gas == 1_125_000_000
    assert bumped.max_fee_per_gas >= replacement_threshold(MAX_FEE)
    assert bumped.max_priority_fee_per_gas >= replacement_threshold(TIP)
    assert bumped.base_fee_per_gas == PENDING.base_fee_per_gas
    assert not bumped.capped


def test_the_bump_rounds_up_so_the_smallest_fees_still_clear():
    fees = Eip1559Fees(
        base_fee_per_gas=7,
        max_fee_per_gas=19,
        max_priority_fee_per_gas=3,
        max_fee_ceiling=gwei(1),
        uncapped_max_fee_per_gas=19,
    )

    bumped = bump_fees(fees, bps=MIN_REPLACEMENT_BUMP_BPS)

    assert (bumped.max_fee_per_gas, bumped.max_priority_fee_per_gas) == (21, 4)
    assert bumped.max_fee_per_gas >= replacement_threshold(19)
    assert bumped.max_priority_fee_per_gas >= replacement_threshold(3)


def test_a_ceiling_trims_a_bump_that_still_clears():
    ceiling = replacement_threshold(MAX_FEE)

    bumped = bump_fees(PENDING, max_fee_ceiling=ceiling)

    assert bumped.max_fee_per_gas == ceiling
    assert bumped.capped
    assert bumped.max_priority_fee_per_gas >= replacement_threshold(TIP)
    assert bumped.max_priority_fee_per_gas <= ceiling - bumped.base_fee_per_gas


def test_a_ceiling_under_the_threshold_is_refused():
    with pytest.raises(UnderpricedReplacement) as raised:
        bump_fees(PENDING, max_fee_ceiling=replacement_threshold(MAX_FEE) - 1)

    assert raised.value.field == "maxFeePerGas"
    assert raised.value.previous == MAX_FEE
    assert raised.value.threshold == replacement_threshold(MAX_FEE)
    assert "underpriced" in str(raised.value)


def test_fees_the_ceiling_already_bound_cannot_be_bumped_under_it():
    capped = estimate_fees(
        base_fee_per_gas=gwei(24),
        priority_fee_per_gas=gwei(1),
        max_fee_ceiling=gwei(25),
    )

    assert capped.capped
    with pytest.raises(UnderpricedReplacement):
        bump_fees(capped)

    raised_ceiling = bump_fees(capped, max_fee_ceiling=gwei(40))

    assert raised_ceiling.max_fee_per_gas == 28_125_000_000
    assert raised_ceiling.max_fee_per_gas >= replacement_threshold(
        capped.max_fee_per_gas
    )


def test_a_bump_under_what_a_pool_demands_is_refused():
    with pytest.raises(ValueError):
        bump_fees(PENDING, bps=MIN_REPLACEMENT_BUMP_BPS - 1)
    with pytest.raises(ValueError):
        bump_fees(PENDING, bps=MAX_REPLACEMENT_BUMP_BPS + 1)
    with pytest.raises(TypeError):
        bump_fees(PENDING, bps=True)
    with pytest.raises(TypeError):
        bump_fees({"maxFeePerGas": MAX_FEE})


def test_a_replacement_is_the_same_transaction_at_a_higher_price():
    original = transaction()

    replacement = replace_transaction(original, fees=bump_fees(PENDING))

    for field in ("type", "chainId", "nonce", "to", "value", "data", "gas"):
        assert replacement[field] == original[field]
    assert replacement["maxFeePerGas"] == 35_296_875_000
    assert replacement["maxPriorityFeePerGas"] == 1_125_000_000
    assert original["maxFeePerGas"] == MAX_FEE


def test_sending_the_same_price_again_is_refused():
    with pytest.raises(UnderpricedReplacement) as raised:
        replace_transaction(transaction(), fees=PENDING)

    assert raised.value.field == "maxFeePerGas"
    assert raised.value.previous == MAX_FEE
    assert raised.value.offered == MAX_FEE


def test_raising_the_cap_and_leaving_the_tip_is_refused():
    cap_only = Eip1559Fees(
        base_fee_per_gas=PENDING.base_fee_per_gas,
        max_fee_per_gas=35_296_875_000,
        max_priority_fee_per_gas=TIP,
        max_fee_ceiling=gwei(60),
        uncapped_max_fee_per_gas=35_296_875_000,
    )

    with pytest.raises(UnderpricedReplacement) as raised:
        replace_transaction(transaction(), fees=cap_only)

    assert raised.value.field == "maxPriorityFeePerGas"
    assert raised.value.threshold == replacement_threshold(TIP)


def test_freshly_estimated_fees_are_checked_against_the_stuck_price_too():
    repriced = estimate_fees(
        base_fee_per_gas=gwei(40),
        priority_fee_per_gas=gwei(2),
        max_fee_ceiling=gwei(90),
    )

    replacement = replace_transaction(transaction(), fees=repriced)

    assert replacement["maxFeePerGas"] == repriced.max_fee_per_gas
    assert replacement["maxPriorityFeePerGas"] == repriced.max_priority_fee_per_gas
    assert replacement["nonce"] == 7

    with pytest.raises(UnderpricedReplacement):
        replace_transaction(transaction(fees=repriced), fees=bump_fees(PENDING))


def test_a_transaction_that_cannot_be_replaced_says_what_is_wrong_with_it():
    original = transaction()
    without_nonce = {
        field: value for field, value in original.items() if field != "nonce"
    }

    with pytest.raises(ValueError) as raised:
        replace_transaction(without_nonce, fees=bump_fees(PENDING))
    assert "nonce" in str(raised.value)

    with pytest.raises(ValueError):
        replace_transaction(transaction(type=1), fees=bump_fees(PENDING))
    with pytest.raises(TypeError):
        replace_transaction([("nonce", 7)], fees=bump_fees(PENDING))
    with pytest.raises(TypeError):
        replace_transaction(original, fees=original)
