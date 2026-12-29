"""Unit conversion where the ranges end: 0 and 255 decimals, 0 and uint256 max.

The largest uint256 has 78 digits, far past the 28 a default Decimal context
keeps, so a conversion that rounded anywhere would show up here first. Every
comparison is exact: no tolerance, and no value rebuilt by the code under test.
"""

from decimal import Decimal

import pytest

from erc20_transfers import (
    MAX_DECIMALS,
    UINT256_MAX,
    TokenAmount,
    encode_uint256,
    from_units,
    to_units,
)

MAX_DIGITS = str(UINT256_MAX)


def human(units: int, decimals: int) -> Decimal:
    """The exact amount, parsed from text so that no context can round it."""
    return Decimal(f"{units}e-{decimals}")


def test_uint256_max_at_255_decimals_round_trips_exactly():
    amount = from_units(UINT256_MAX, decimals=MAX_DECIMALS)

    assert amount.as_tuple() == (0, tuple(map(int, MAX_DIGITS)), -MAX_DECIMALS)
    assert to_units(amount, decimals=MAX_DECIMALS) == UINT256_MAX


def test_uint256_max_at_255_decimals_survives_being_written_out():
    written = str(TokenAmount(units=UINT256_MAX, decimals=MAX_DECIMALS))

    assert written == "0." + MAX_DIGITS.rjust(MAX_DECIMALS, "0")
    assert to_units(written, decimals=MAX_DECIMALS) == UINT256_MAX


@pytest.mark.parametrize("amount", ["1e-256", f"{MAX_DIGITS}1e-256"])
def test_one_fractional_digit_past_255_decimals_is_refused(amount):
    with pytest.raises(ValueError, match="needs more than 255 decimals"):
        to_units(Decimal(amount), decimals=MAX_DECIMALS)
    with pytest.raises(ValueError, match="needs more than 255 decimals"):
        TokenAmount.of(Decimal(amount), decimals=MAX_DECIMALS)


@pytest.mark.parametrize("units", [0, 1, UINT256_MAX])
def test_zero_decimals_takes_integers_as_they_are(units):
    assert to_units(units, decimals=0) == units
    assert to_units(str(units), decimals=0) == units
    assert from_units(units, decimals=0) == units
    assert str(TokenAmount(units=units, decimals=0)) == str(units)


@pytest.mark.parametrize("amount", ["0.1", "1.5", f"{MAX_DIGITS}.5"])
def test_zero_decimals_refuses_any_fraction(amount):
    with pytest.raises(ValueError, match="needs more than 0 decimals"):
        to_units(Decimal(amount), decimals=0)
    with pytest.raises(ValueError, match="needs more than 0 decimals"):
        TokenAmount.of(amount, decimals=0)


@pytest.mark.parametrize("decimals", [0, MAX_DECIMALS])
def test_one_unit_past_uint256_max_is_refused(decimals):
    with pytest.raises(ValueError, match="exceeds uint256 range"):
        to_units(human(UINT256_MAX + 1, decimals), decimals=decimals)
    with pytest.raises(ValueError, match="exceeds uint256 range"):
        from_units(UINT256_MAX + 1, decimals=decimals)


@pytest.mark.parametrize("decimals", [0, MAX_DECIMALS])
@pytest.mark.parametrize("units", [0, 1, UINT256_MAX])
def test_a_typed_amount_and_a_returned_word_agree(units, decimals):
    amount = human(units, decimals)

    typed = TokenAmount.of(amount, decimals=decimals)
    returned = TokenAmount.from_return_data(encode_uint256(units), decimals=decimals)

    assert typed == returned
    assert typed.units == units
    assert typed.amount == returned.amount == amount
    assert str(typed) == str(returned)
