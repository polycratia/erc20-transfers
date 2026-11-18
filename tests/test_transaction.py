"""The transaction a token call travels in: every field, and what it refuses.

The fee numbers below are derived from a fixed base fee and tip rather than
read off a fixture, so a change in the assembled dict shows up here as the
field that changed and not as arithmetic to redo.
"""

import pytest

from erc20_transfers import (
    APPROVE_SELECTOR,
    DEFAULT_GAS_MARGIN_BPS,
    MAX_GAS_MARGIN_BPS,
    MIN_GAS_LIMIT,
    TOKEN_SELECTORS,
    TRANSACTION_TYPE,
    TRANSFER_FROM_SELECTOR,
    TRANSFER_SELECTOR,
    UINT256_MAX,
    ForeignCallData,
    build_token_transaction,
    decode_uint256,
    encode_allowance,
    encode_approve,
    encode_transfer,
    encode_transfer_from,
    estimate_fees,
    gas_with_margin,
    gwei,
    plan_approval,
    priority_fee_from_history,
)

ALICE = "0x1111111111111111111111111111111111111111"
BOB = "0x2222222222222222222222222222222222222222"
USDT = "0xdAC17F958D2ee523a2206206994597C13D831ec7"
USDT_LOWER = USDT.lower()

AMOUNT = 1_500_000
GAS_LIMIT = 65_000

TRANSFER = encode_transfer(to=BOB, amount=AMOUNT)
TRANSFER_FROM = encode_transfer_from(sender=ALICE, to=BOB, amount=AMOUNT)
APPROVE = encode_approve(spender=BOB, amount=AMOUNT)

FEES = estimate_fees(
    base_fee_per_gas=gwei(24),
    priority_fee_per_gas=gwei("1.1"),
    max_fee_ceiling=gwei(60),
)
# The same base fee and tip under a ceiling that binds, and under one that
# binds so hard the tip has to be trimmed to fit beneath it.
CAPPED_FEES = estimate_fees(
    base_fee_per_gas=gwei(24),
    priority_fee_per_gas=gwei("1.1"),
    max_fee_ceiling=gwei(28),
)
TRIMMED_FEES = estimate_fees(
    base_fee_per_gas=gwei(24),
    priority_fee_per_gas=gwei("1.1"),
    max_fee_ceiling=24_500_000_000,
)


def build(**overrides):
    arguments = {
        "chain_id": 1,
        "nonce": 7,
        "token": USDT,
        "data": TRANSFER,
        "fees": FEES,
        "gas_limit": GAS_LIMIT,
    }

    return build_token_transaction(**(arguments | overrides))


def allowance_of(chain, token, owner, spender):
    return decode_uint256(
        chain.eth_call(token, encode_allowance(owner=owner, spender=spender))
    )


def test_every_field_of_the_type_2_transaction():
    transaction = build()

    assert transaction == {
        "type": 2,
        "chainId": 1,
        "nonce": 7,
        "to": USDT_LOWER,
        "value": 0,
        "data": TRANSFER,
        "gas": 65_000,
        "maxFeePerGas": 31_475_000_000,
        "maxPriorityFeePerGas": 1_100_000_000,
    }
    assert transaction["type"] == TRANSACTION_TYPE
    assert transaction["maxFeePerGas"] == FEES.max_fee_per_gas


def test_the_value_is_pinned_to_zero_and_cannot_be_given():
    assert build()["value"] == 0

    with pytest.raises(TypeError):
        build_token_transaction(
            chain_id=1,
            nonce=7,
            token=USDT,
            data=TRANSFER,
            fees=FEES,
            gas_limit=GAS_LIMIT,
            value=1,
        )


def test_the_three_token_calls_are_the_ones_accepted():
    for data in (TRANSFER, TRANSFER_FROM, APPROVE):
        assert build(data=data)["data"] == data


def test_the_selector_table_is_the_three_calls_and_cannot_be_extended():
    assert dict(TOKEN_SELECTORS) == {
        TRANSFER_SELECTOR: "transfer(address,uint256)",
        TRANSFER_FROM_SELECTOR: "transferFrom(address,address,uint256)",
        APPROVE_SELECTOR: "approve(address,uint256)",
    }
    assert [len(data) for data in (TRANSFER, TRANSFER_FROM, APPROVE)] == [68, 100, 68]

    with pytest.raises(TypeError):
        TOKEN_SELECTORS[TRANSFER_SELECTOR] = "transfer(address,uint256)"


def test_call_data_for_another_function_is_refused():
    with pytest.raises(ForeignCallData):
        build(data=encode_allowance(owner=ALICE, spender=BOB))
    with pytest.raises(ForeignCallData):
        build(data=b"")
    with pytest.raises(ForeignCallData):
        build(data=bytes.fromhex("deadbeef") + TRANSFER[4:])


def test_token_call_data_of_the_wrong_length_is_refused():
    with pytest.raises(ForeignCallData):
        build(data=TRANSFER[:4])
    with pytest.raises(ForeignCallData):
        build(data=TRANSFER + b"\x00" * 32)
    with pytest.raises(ForeignCallData):
        build(data=TRANSFER_FROM[: len(TRANSFER)])
    with pytest.raises(TypeError):
        build(data="0x" + TRANSFER.hex())


def test_refused_call_data_says_which_call_it_wanted():
    assert issubclass(ForeignCallData, ValueError)

    with pytest.raises(ValueError):
        build(data=encode_allowance(owner=ALICE, spender=BOB))
    with pytest.raises(ForeignCallData, match="call data is empty"):
        build(data=b"")
    with pytest.raises(ForeignCallData, match="takes 68 bytes"):
        build(data=TRANSFER[:4])
    with pytest.raises(ForeignCallData, match="takes 100 bytes"):
        build(data=TRANSFER_FROM[:-1])
    with pytest.raises(ForeignCallData, match="takes 68 bytes"):
        build(data=APPROVE + b"\x00")
    # Shorter than a selector: there is nothing to look up, so it is foreign.
    with pytest.raises(
        ForeignCallData, match="is not a transfer, transferFrom or approve"
    ):
        build(data=TRANSFER[:3])


def test_call_data_is_taken_as_bytes_and_handed_back_as_bytes():
    transaction = build(data=bytearray(TRANSFER))

    assert transaction["data"] == TRANSFER
    assert isinstance(transaction["data"], bytes)

    with pytest.raises(TypeError):
        build(data=memoryview(TRANSFER))
    with pytest.raises(TypeError):
        build(data=list(TRANSFER))
    with pytest.raises(TypeError):
        build(data=None)


def test_the_chain_id_is_required_and_never_zero():
    assert build(chain_id=137)["chainId"] == 137

    with pytest.raises(TypeError):
        build_token_transaction(
            nonce=7, token=USDT, data=TRANSFER, fees=FEES, gas_limit=GAS_LIMIT
        )
    with pytest.raises(ValueError, match="chain_id must not be 0"):
        build(chain_id=0)
    with pytest.raises(ValueError):
        build(chain_id=-1)
    with pytest.raises(TypeError):
        build(chain_id=True)


def test_the_remaining_fields_are_validated():
    assert build(nonce=0)["nonce"] == 0

    with pytest.raises(ValueError):
        build(nonce=-1)
    with pytest.raises(TypeError):
        build(nonce=True)
    with pytest.raises(ValueError):
        build(gas_limit=MIN_GAS_LIMIT - 1)
    with pytest.raises(ValueError):
        build(token="0x1234")
    with pytest.raises(TypeError):
        build(fees=FEES.as_transaction_fields())


def test_the_nonce_and_chain_id_reach_as_far_as_a_uint256():
    assert build(nonce=UINT256_MAX)["nonce"] == UINT256_MAX
    assert build(chain_id=11_155_111)["chainId"] == 11_155_111

    with pytest.raises(ValueError):
        build(nonce=UINT256_MAX + 1)
    with pytest.raises(ValueError):
        build(chain_id=UINT256_MAX + 1)


def test_the_token_address_is_normalized_into_the_to_field():
    assert build(token=USDT.upper())["to"] == USDT_LOWER
    assert build(token=USDT_LOWER[2:])["to"] == USDT_LOWER
    assert build(token=f"  {USDT}  ")["to"] == USDT_LOWER

    with pytest.raises(TypeError):
        build(token=bytes.fromhex(USDT_LOWER[2:]))
    with pytest.raises(ValueError):
        build(token="0x" + "z" * 40)


def test_the_gas_limit_starts_at_the_intrinsic_cost():
    assert build(gas_limit=MIN_GAS_LIMIT)["gas"] == MIN_GAS_LIMIT
    assert build(gas_limit=gas_with_margin(MIN_GAS_LIMIT))["gas"] == 26_250

    with pytest.raises(ValueError):
        build(gas_limit=0)
    with pytest.raises(TypeError):
        build(gas_limit=65_000.0)


def test_a_bound_ceiling_reaches_the_transaction_as_the_fees_allow():
    capped = build(fees=CAPPED_FEES)
    trimmed = build(fees=TRIMMED_FEES)

    assert CAPPED_FEES.capped and TRIMMED_FEES.capped
    assert capped["maxFeePerGas"] == gwei(28)
    assert capped["maxPriorityFeePerGas"] == gwei("1.1")
    assert trimmed["maxFeePerGas"] == 24_500_000_000
    assert trimmed["maxPriorityFeePerGas"] == 500_000_000
    # The tip a transaction advertises is one it can honour under its max fee.
    assert (
        trimmed["maxFeePerGas"] - trimmed["maxPriorityFeePerGas"]
        == TRIMMED_FEES.base_fee_per_gas
    )


def test_the_margin_is_bps_over_the_estimate_rounded_up():
    assert gas_with_margin(65_000, 2_500) == 81_250
    assert gas_with_margin(65_000) == gas_with_margin(65_000, DEFAULT_GAS_MARGIN_BPS)
    assert gas_with_margin(65_000, 0) == 65_000
    assert gas_with_margin(65_000, MAX_GAS_MARGIN_BPS) == 130_000
    # 21001 at one basis point is 2.1001 units of margin, so three are added.
    assert gas_with_margin(21_001, 1) == 21_004


def test_the_margin_rounds_up_from_the_smallest_estimate_there_is():
    assert gas_with_margin(MIN_GAS_LIMIT, 1) == 21_003
    assert gas_with_margin(MIN_GAS_LIMIT) == 26_250
    assert gas_with_margin(21_001, 2_500) == 26_252
    assert gas_with_margin(100_000, MAX_GAS_MARGIN_BPS) == 200_000


def test_the_estimate_and_the_margin_are_bounded():
    with pytest.raises(ValueError):
        gas_with_margin(65_000, -1)
    with pytest.raises(ValueError):
        gas_with_margin(65_000, MAX_GAS_MARGIN_BPS + 1)
    with pytest.raises(TypeError):
        gas_with_margin(65_000, True)
    with pytest.raises(ValueError):
        gas_with_margin(MIN_GAS_LIMIT - 1)
    with pytest.raises(ValueError):
        gas_with_margin(UINT256_MAX + 1)
    with pytest.raises(TypeError):
        gas_with_margin(65_000.0)


def test_the_assembled_transaction_is_what_gets_broadcast(chain, accounts, tokens):
    history = chain.eth_fee_history(5, "latest", (50,))
    fees = estimate_fees(
        base_fee_per_gas=history["baseFeePerGas"][-1],
        priority_fee_per_gas=priority_fee_from_history(
            [block[0] for block in history["reward"]]
        ),
        max_fee_ceiling=gwei(60),
    )
    data = encode_transfer(to=accounts.bob, amount=AMOUNT)

    transaction = build_token_transaction(
        chain_id=1,
        nonce=0,
        token=tokens.usdt,
        data=data,
        fees=fees,
        gas_limit=gas_with_margin(55_000),
    )
    chain.send(
        to=transaction["to"], data=transaction["data"], sender=accounts.alice
    )

    assert transaction["value"] == 0
    assert transaction["gas"] == 68_750
    assert transaction["maxFeePerGas"] == fees.max_fee_per_gas
    assert chain.sent[-1]["data"] == data


def test_each_step_of_an_approval_plan_becomes_its_own_transaction(
    chain, accounts, tokens
):
    chain.send(
        to=tokens.usdt,
        sender=accounts.alice,
        data=encode_approve(spender=accounts.bob, amount=400_000),
    )
    plan = plan_approval(
        spender=accounts.bob,
        current=allowance_of(chain, tokens.usdt, accounts.alice, accounts.bob),
        required=AMOUNT,
    )
    assert plan.resets_first

    transactions = [
        build_token_transaction(
            chain_id=1,
            nonce=nonce,
            token=tokens.usdt,
            data=step.data,
            fees=FEES,
            gas_limit=gas_with_margin(45_000),
        )
        for nonce, step in enumerate(plan.steps, start=11)
    ]
    for transaction in transactions:
        chain.send(
            to=transaction["to"], data=transaction["data"], sender=accounts.alice
        )

    assert [transaction["nonce"] for transaction in transactions] == [11, 12]
    assert [transaction["value"] for transaction in transactions] == [0, 0]
    assert [transaction["to"] for transaction in transactions] == [USDT_LOWER] * 2
    assert allowance_of(chain, tokens.usdt, accounts.alice, accounts.bob) == AMOUNT
