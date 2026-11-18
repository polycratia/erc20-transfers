"""The two reverts a transferFrom can have, told apart before anything is sent.

A short balance and a short allowance revert the same call, so each side is
taken short on its own here, then both at once, then neither.
"""

import dataclasses

import pytest

from erc20_transfers import (
    UINT256_MAX,
    UNLIMITED_ALLOWANCE,
    AllowanceCheck,
    FundsCheck,
    InsufficientAllowance,
    InsufficientBalance,
    check_funds,
    encode_checked_transfer_from,
    encode_transfer_from,
    require_funds,
)

ALICE = "0x1111111111111111111111111111111111111111"
BOB = "0x2222222222222222222222222222222222222222"
CAROL = "0x3333333333333333333333333333333333333333"

AMOUNT = 1_500_000


def funds(*, allowance: int, balance: int):
    return check_funds(
        owner=ALICE,
        spender=BOB,
        required=AMOUNT,
        allowance=allowance,
        balance=balance,
    )


def test_neither_side_short_is_covered_and_encodes():
    check = funds(allowance=AMOUNT, balance=AMOUNT)

    assert check.sufficient
    assert check.short_side is None
    assert check.allowance_shortfall == 0
    assert check.balance_shortfall == 0
    assert "covered on both sides" in check.explain()
    check.raise_for_funds()

    assert encode_checked_transfer_from(
        sender=ALICE,
        spender=BOB,
        to=CAROL,
        amount=AMOUNT,
        allowance=AMOUNT,
        balance=AMOUNT,
    ) == encode_transfer_from(sender=ALICE, to=CAROL, amount=AMOUNT)


def test_a_short_allowance_names_the_allowance():
    check = funds(allowance=400_000, balance=AMOUNT)

    assert check.short_side == "allowance"
    assert check.balance_sufficient and not check.allowance_sufficient
    assert check.allowance_shortfall == 1_100_000
    assert check.allowance_check.shortfall == 1_100_000
    assert "reverts on the allowance, not on the balance" in check.explain()

    with pytest.raises(InsufficientAllowance) as raised:
        check.raise_for_funds()
    assert raised.value.check is check


def test_a_short_balance_names_the_balance():
    check = funds(allowance=AMOUNT, balance=400_000)

    assert check.short_side == "balance"
    assert check.allowance_sufficient and not check.balance_sufficient
    assert check.balance_shortfall == 1_100_000
    assert "reverts on the balance, not on the allowance" in check.explain()

    with pytest.raises(InsufficientBalance) as raised:
        check.raise_for_funds()
    assert raised.value.check.balance == 400_000


def test_both_sides_short_is_raised_as_the_balance():
    check = funds(allowance=400_000, balance=100_000)

    assert check.short_side == "both"
    assert check.allowance_shortfall == 1_100_000
    assert check.balance_shortfall == 1_400_000
    assert "short on both sides" in check.explain()

    with pytest.raises(InsufficientBalance):
        check.raise_for_funds()


def test_nothing_at_all_on_either_side_is_still_the_balance():
    check = funds(allowance=0, balance=0)

    assert check.short_side == "both"
    assert check.allowance_shortfall == AMOUNT
    assert check.balance_shortfall == AMOUNT
    assert "approving more does not make the missing tokens appear" in check.explain()

    with pytest.raises(InsufficientBalance):
        check.raise_for_funds()


def test_one_unit_short_on_either_side_is_still_short():
    allowance_short = funds(allowance=AMOUNT - 1, balance=AMOUNT)
    balance_short = funds(allowance=AMOUNT, balance=AMOUNT - 1)

    assert allowance_short.short_side == "allowance"
    assert allowance_short.allowance_shortfall == 1
    assert balance_short.short_side == "balance"
    assert balance_short.balance_shortfall == 1

    with pytest.raises(InsufficientAllowance):
        allowance_short.raise_for_funds()
    with pytest.raises(InsufficientBalance):
        balance_short.raise_for_funds()


def test_the_two_reverts_are_not_the_same_exception():
    assert not issubclass(InsufficientBalance, InsufficientAllowance)
    assert not issubclass(InsufficientAllowance, InsufficientBalance)

    with pytest.raises(InsufficientBalance):
        require_funds(
            owner=ALICE, spender=BOB, required=AMOUNT, allowance=AMOUNT, balance=0
        )
    with pytest.raises(InsufficientAllowance):
        require_funds(
            owner=ALICE, spender=BOB, required=AMOUNT, allowance=0, balance=AMOUNT
        )


def test_the_exception_carries_the_explanation_it_was_built_from():
    check = funds(allowance=400_000, balance=AMOUNT)

    with pytest.raises(InsufficientAllowance) as raised:
        check.raise_for_funds()

    assert str(raised.value) == check.explain()
    assert isinstance(raised.value, RuntimeError)
    assert not isinstance(raised.value, ValueError)


def test_the_allowance_side_stands_on_its_own():
    side = funds(allowance=400_000, balance=AMOUNT).allowance_check

    assert isinstance(side, AllowanceCheck)
    assert (side.owner, side.spender) == (ALICE, BOB)
    assert (side.required, side.current) == (AMOUNT, 400_000)
    assert not side.sufficient and side.shortfall == 1_100_000
    assert "approves at least 1500000" in side.explain()
    assert funds(allowance=UNLIMITED_ALLOWANCE, balance=0).allowance_check.unlimited


def test_an_unlimited_allowance_does_not_cover_a_missing_balance():
    check = funds(allowance=UNLIMITED_ALLOWANCE, balance=0)

    assert check.unlimited_allowance
    assert check.short_side == "balance"
    assert "an unlimited allowance" in check.explain()


def test_the_largest_amounts_a_uint256_holds_still_check_out():
    check = check_funds(
        owner=ALICE,
        spender=BOB,
        required=UINT256_MAX,
        allowance=UNLIMITED_ALLOWANCE,
        balance=UINT256_MAX,
    )

    assert check.sufficient
    assert check.unlimited_allowance
    assert "an unlimited allowance" in check.explain()

    with pytest.raises(ValueError):
        check_funds(
            owner=ALICE,
            spender=BOB,
            required=UINT256_MAX + 1,
            allowance=0,
            balance=0,
        )
    with pytest.raises(ValueError):
        funds(allowance=UINT256_MAX + 1, balance=0)
    with pytest.raises(ValueError):
        funds(allowance=0, balance=UINT256_MAX + 1)


def test_a_transfer_of_nothing_is_covered_by_nothing():
    check = check_funds(
        owner=ALICE, spender=BOB, required=0, allowance=0, balance=0
    )

    assert check.sufficient
    assert check.short_side is None
    assert encode_checked_transfer_from(
        sender=ALICE, spender=BOB, to=CAROL, amount=0, allowance=0, balance=0
    ) == encode_transfer_from(sender=ALICE, to=CAROL, amount=0)


def test_a_short_balance_produces_no_call_data():
    with pytest.raises(InsufficientBalance):
        encode_checked_transfer_from(
            sender=ALICE,
            spender=BOB,
            to=CAROL,
            amount=AMOUNT,
            allowance=AMOUNT,
            balance=0,
        )


def test_the_short_side_is_named_before_the_recipient_is_encoded():
    with pytest.raises(InsufficientAllowance):
        encode_checked_transfer_from(
            sender=ALICE,
            spender=BOB,
            to="0x1234",
            amount=AMOUNT,
            allowance=0,
            balance=AMOUNT,
        )
    with pytest.raises(ValueError):
        encode_checked_transfer_from(
            sender=ALICE,
            spender=BOB,
            to="0x1234",
            amount=AMOUNT,
            allowance=AMOUNT,
            balance=AMOUNT,
        )


def test_the_amount_is_bounded_through_the_encoder_too():
    with pytest.raises(ValueError):
        encode_checked_transfer_from(
            sender=ALICE, spender=BOB, to=CAROL, amount=-1, allowance=0, balance=0
        )
    with pytest.raises(TypeError):
        encode_checked_transfer_from(
            sender=ALICE, spender=BOB, to=CAROL, amount=True, allowance=1, balance=1
        )


def test_require_funds_hands_back_the_check_it_passed():
    check = require_funds(
        owner=ALICE, spender=BOB, required=AMOUNT, allowance=AMOUNT, balance=AMOUNT
    )

    assert isinstance(check, FundsCheck)
    assert check.sufficient
    assert (check.owner, check.spender) == (ALICE, BOB)


def test_a_check_cannot_be_edited_after_the_numbers_were_read():
    check = funds(allowance=400_000, balance=AMOUNT)

    with pytest.raises(dataclasses.FrozenInstanceError):
        check.allowance = AMOUNT


def test_addresses_are_normalized_and_both_numbers_validated():
    assert check_funds(
        owner=ALICE.upper().replace("0X", "0x"),
        spender=BOB,
        required=1,
        allowance=1,
        balance=1,
    ).owner == ALICE
    assert check_funds(
        owner=ALICE[2:], spender=BOB[2:], required=1, allowance=1, balance=1
    ).spender == BOB

    with pytest.raises(ValueError):
        funds(allowance=1, balance=-1)
    with pytest.raises(TypeError):
        funds(allowance=True, balance=1)
    with pytest.raises(TypeError):
        check_funds(
            owner=b"\x11" * 20, spender=BOB, required=1, allowance=1, balance=1
        )
