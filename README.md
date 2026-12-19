# erc20-transfers

ERC-20 transfers done right: allowances before `transferFrom`, gas strategy, and
transactions that are actually broadcast.

## Status

Pre-alpha. The public API is not stable yet.

## Installation

```bash
pip install erc20-transfers
```

From source:

```bash
git clone https://github.com/polycratia/erc20-transfers
cd erc20-transfers
pip install -e .
```

## Moving tokens without losing them

A transfer that reverts is the cheap failure: nothing moved, the error says
why, and the next attempt can be better. The expensive failures are the quiet
ones. A payout a million times too large because the token counts in six
decimals and the code assumed eighteen. A `transferFrom` with no allowance
behind it. A `True` read off a simulation that signed nothing and broadcast
nothing.

Those three are the sections below. Everything after them — gas, and the tokens
that do not implement what they claim — is the same habit applied further out:
read what the chain says, and never stand in for it with a constant.

### The decimals trap

Every amount in this package is an integer of the token's smallest unit. How
many of those make one token is the token's own business: USDT and USDC use 6
decimals, DAI and most others 18, WBTC 8, a few none at all. Assuming 18
against a 6-decimal token scales every amount by 10\*\*12 — the difference
between paying out 1.5 USDT and paying out 1.5 million of them, in a
transaction that succeeds and cannot be taken back.

So nothing here has a default. `decimals` is read from the token and passed
explicitly:

```python
from decimal import Decimal

from erc20_transfers import (
    TokenAmount,
    decode_decimals,
    encode_balance_of,
    encode_decimals,
    encode_transfer,
    from_units,
    to_units,
)

alice = "0x1111111111111111111111111111111111111111"
bob = "0x2222222222222222222222222222222222222222"

decimals = decode_decimals(eth_call(token, encode_decimals()))

amount = to_units(Decimal("1.5"), decimals=decimals)  # 1500000 on USDT
data = encode_transfer(to=bob, amount=amount)

balance = TokenAmount.from_return_data(
    eth_call(token, encode_balance_of(account=alice)), decimals=decimals
)
print(balance.amount, balance.units)  # 1.500000 1500000
```

Conversion is exact: amounts are `Decimal`, floats are refused, and
`to_units(Decimal("1.0000005"), decimals=6)` raises rather than dropping the
digit the token cannot hold. `from_units` goes the other way for a value read
off the chain, and `TokenAmount` keeps an on-chain integer together with the
scale it was read at, so the number is harder to pass on without it.

### The allowance dance

`transfer` moves your own tokens and needs nothing but a balance. `transferFrom`
moves someone else's, and works only while that someone has approved the
spender for at least the amount being moved. Miss that and the call reverts
after the gas has been spent finding out.

Four steps, in order: read the allowance and the owner's balance, raise the
allowance if it is short, encode the transfer against the values you read.

```python
from erc20_transfers import (
    check_funds,
    decode_uint256,
    encode_allowance,
    encode_balance_of,
    encode_checked_transfer_from,
    encode_transfer,
    plan_approval,
)

allowance = decode_uint256(eth_call(token, encode_allowance(owner=alice, spender=bob)))
balance = decode_uint256(eth_call(token, encode_balance_of(account=alice)))
```

The raise is where the dance comes in. USDT and a handful of others reject an
`approve` that moves a non-zero allowance straight to another non-zero value —
the check sits in their source and the transaction reverts. Going through zero
works on every token and costs one extra transaction, so it is the default:

```python
plan = plan_approval(spender=bob, current=allowance, required=1_500_000)
for step in plan.steps:
    send(token, step.data)  # in order, each waiting for its own receipt

print(plan.explain())
# two transactions: set the allowance of 400000 to zero, then approve 1500000; ...
```

`plan.needed` says whether anything has to be sent at all, `plan.resets_first`
whether the detour is in the plan, and `reset_first=False` skips it for a token
you know accepts the direct overwrite. `requires_zero_first_allowance(token)`
reads a short mainnet-only registry: a true answer means the reset is
mandatory, a false one only means the token is not on the list. Only raising an
allowance is planned — to lower one, plan for `required=0` and approve the new
value afterwards.

With both numbers in hand, the transfer is encoded against them rather than
against hope:

```python
data = encode_checked_transfer_from(
    sender=alice,
    spender=bob,
    to=bob,
    amount=1_500_000,
    allowance=allowance,
    balance=balance,
)
```

### Two reverts that look alike

`transferFrom` needs two things at once: an allowance large enough for the
amount, and an owner whose balance actually holds it. Short on either and the
call reverts — the same failed transaction, the same spent gas, and a revert
string that depends on the token. Told apart before anything is sent they point
at different fixes: a short allowance is one `approve` away, a short balance is
tokens that are not there and no approval conjures them.

So no call data is produced when either side falls short, and the exception
names the side. `InsufficientAllowance` carries the allowance numbers:

```
0x2222...2222 holds 1500000, enough for 1500000, but 0x1111...1111 holds an
allowance of 400000 and needs 1100000 more; transferFrom reverts on the
allowance, not on the balance
```

and `InsufficientBalance` the other side:

```
0x2222...2222 holds an allowance of 1500000 from 0x1111...1111, enough for
1500000, but 0x1111...1111 holds only 400000 and needs 1100000 more;
transferFrom reverts on the balance, not on the allowance
```

The two are separate types, neither a subclass of the other. When both sides
are short, `InsufficientBalance` is raised first: it is the one an `approve`
cannot fix.

To branch instead of raising, ask first:

```python
check = check_funds(
    owner=alice, spender=bob, required=1_500_000, allowance=allowance, balance=balance
)
if not check.sufficient:
    print(check.short_side)  # "allowance", "balance" or "both"
    print(check.explain())   # also: allowance_shortfall, balance_shortfall
```

`require_funds` is the same check that raises, and `check.allowance_check` is
the allowance side on its own — a `check_allowance` result, for the places where
the balance is somebody else's problem.

Sending your own tokens skips the whole figure:

```python
data = encode_transfer(to=bob, amount=1_500_000)
```

### `.call()` is not a send

`eth_call` — `.call()` in web3.py — runs a function against a local copy of
state and hands back what it would have returned. Nothing is signed, nothing
reaches a mempool, no receipt is produced. A `True` from `transferFrom` under
`.call()` means "this would work"; it never means "the tokens moved". A revert
from it means "this will not work", not "a transaction failed".

Use it for the reads that guard a transfer — `allowance`, `balanceOf`,
`decimals` — and for a dry run of the transfer itself. Moving tokens needs a
signed transaction and `eth_sendRawTransaction`:

```python
from erc20_transfers import decode_transfer_result, decode_uint256, encode_balance_of

balance = decode_uint256(eth_call(token, encode_balance_of(account=alice)))
would_work = decode_transfer_result(eth_call(token, data))  # a rehearsal, not a send
# ... sign `data` into a transaction and broadcast it; the tokens move there ...
```

The receipt that comes back is necessary and still not sufficient: a token may
return `false` without reverting, and the receipt carries status 1 all the same.
What the transfer returned is one witness; the log it emitted is the other.

### The log is the proof

A transfer that moves tokens emits `Transfer(address indexed from, address
indexed to, uint256 value)`, and the receipt carries it. Status 1 says only
that the transaction executed without reverting; the log says the balances
changed. A token that returns `false` instead of reverting emits nothing, so a
missing log is exactly what that quiet failure looks like on-chain:

```python
from erc20_transfers import confirm_transfers

receipt = eth_get_transaction_receipt(tx_hash)  # once the transaction is mined

events = confirm_transfers(receipt, token=token, to=bob)
print(events[0].value, events[0].sender)  # 1500000 0x1111...1111
```

`confirm_transfers` raises `TransactionReverted` on status 0 and `NothingMoved`
on status 1 with no matching log. `NothingMoved.tokens` holds the distinct
contracts whose `Transfer` logs the receipt did carry: empty when the
transaction logged no transfer at all, which is what a `false` return looks
like, and some other address when tokens moved but not the ones being
confirmed — a transfer sent to the wrong contract reads that way.

`NothingMoved.emitters` names every contract that logged anything at all, so
that empty case still says what the transaction did instead. The token among
them with no `Transfer` from it is the quiet `false` return written out: the
call reached the contract, the contract logged something else, and no balance
changed. An empty `emitters` is a transaction that logged nothing whatsoever.

The pieces work on their own too:
`find_transfers(logs, token=..., to=...)` picks the transfers out of a receipt
that touched several contracts and passes over every other event, and
`decode_transfer_log(log)` reads one log into a `TransferEvent(token, sender,
to, value)`. `TRANSFER_TOPIC` is the hash of the event signature, spelled out
here the way the selectors are. A `Transfer` log with four topics belongs to an
ERC-721 — the same signature, with the token id indexed where ERC-20 leaves the
value in the data — so it is refused rather than read as an amount.

The value in the log is what arrived, which is not always what was sent. The
tokens that make those differ are next.

## Gas is priced by the chain, not by a constant

Since London a transaction names `maxFeePerGas` and `maxPriorityFeePerGas`
rather than one `gasPrice`. The base fee in between is set by the protocol,
burned, moves by up to 1/8 per block, and is refunded above what the block
charged — so both numbers are read from recent blocks and bounded by a ceiling
you choose:

```python
from erc20_transfers import estimate_fees, gwei, priority_fee_from_history

history = eth_fee_history(10, "latest", [50])  # ten blocks, median tip

fees = estimate_fees(
    base_fee_per_gas=history["baseFeePerGas"][-1],  # what the next block charges
    priority_fee_per_gas=priority_fee_from_history(
        [block[0] for block in history["reward"]]
    ),
    max_fee_ceiling=gwei(60),
)

tx = {"to": token, "data": data, **fees.as_transaction_fields()}
print(fees.explain())
# base fee 24.31 gwei, paying up to 31.87 gwei with a 1.1 gwei tip
```

`max_fee_ceiling` is required and never exceeded. When it binds, `fees.capped`
is true and `explain()` says what was given up; when it sits below the base fee
the next block will charge, `FeeCeilingTooLow` is raised instead of returning
fees no block would accept. `headroom_blocks` (2 by default) decides how much
base-fee growth the transaction can outlast while it waits; `base_fee_headroom`
and `next_base_fee` expose that arithmetic on its own.

### The transaction it travels in

Two priced fields are not a transaction. The rest of it says which chain the
signature is good for, which nonce it spends, how much gas it may burn, and —
for a token call — that it carries no ether:

```python
from erc20_transfers import build_token_transaction, gas_with_margin

transaction = build_token_transaction(
    chain_id=1,
    nonce=eth_get_transaction_count(alice, "pending"),
    token=token,
    data=data,
    fees=fees,
    gas_limit=gas_with_margin(eth_estimate_gas({"to": token, "data": data})),
)
# {'type': 2, 'chainId': 1, 'nonce': 7, 'to': '0xdac1...', 'value': 0, ...}
```

`value` is not an argument and is always 0: a token balance is a number in the
contract's storage, so nothing about the transfer depends on the ether the
transaction carries, and ether sent along with it is at best stuck in a
contract that never looks at it. `chain_id` is required for the opposite
reason — it is signed into the transaction, and leaving it out makes the
signature good on every chain the sender has that nonce on.

`data` has to be a `transfer`, `transferFrom` or `approve` of the length that
call takes, or `ForeignCallData` is raised: a transaction assembled here is one
that moves tokens, not one that happens to be addressed to a token.
`gas_with_margin` raises an `eth_estimateGas` result by 2500 basis points by
default — the estimate is measured against current state, and a transfer that
writes a recipient's balance slot from zero pays for a slot the estimate may
not have seen. Unused gas is refunded; running out is a transaction that pays
for every opcode it ran and moves nothing.

### The nonce it spends

An account's transactions are mined in nonce order and with no gaps: nonce 8
waits for nonce 7 however much either of them pays. So the two counts a node
reports are not interchangeable. `eth_getTransactionCount(alice, "latest")`
counts what has been mined, `"pending"` that plus what the pool is holding, and
signing against "latest" while something is still in flight reuses a nonce that
is already claimed — a replacement nobody meant to make, which either displaces
the earlier transaction or is dropped as underpriced.

Both are read, because either alone hides something:

```python
from erc20_transfers import plan_nonces

nonces = plan_nonces(
    latest=eth_get_transaction_count(alice, "latest"),
    pending=eth_get_transaction_count(alice, "pending"),
)

for nonce, step in zip(nonces.allocate(len(plan.steps)), plan.steps):
    send(token, step.data, nonce=nonce)  # consecutive, in this order

print(nonces.explain())
# 3 transactions are waiting from nonce 7 up, so nonce 10 is next and cannot
# be mined before them; replacing nonce 7 is what moves the queue
```

`nonces.next` is the nonce to sign and `allocate(n)` the consecutive run a
multi-step send needs — the two approvals of the allowance dance and the
transfer after them, whose nonces have to be assigned up front since each is
signed before the one before it is mined. A plan with no steps allocates
nothing rather than raising.

`in_flight` is the gap between the counts and `blocking_nonce` the oldest nonce
still waiting. That one is the nonce to replace: a transaction added at
`nonces.next` joins the back of the queue, while the queue itself only moves
when its first nonce does. Allocating past the 16 executable slots a pool keeps
for one account raises `TooManyInFlight`, since a transaction past them is held
only while the pool has room; a pending count below the mined one raises
`NonceGap`, as the two reads cannot be of the same account.

## Tokens that do not follow the standard

ERC-20 is an interface, not an enforcement. Two deviations remain beyond the
allowance reset already covered, and both are common enough among the most
traded tokens that ignoring them is a bug rather than a simplification.

**A transfer that returns nothing.** USDT and its contemporaries were written
before the `bool` return was settled; they revert on failure and return no data
on success. Reading that empty return as a failure stalls a payment that
already happened, so silence is a success — and a word that is neither `0` nor
`1` is refused rather than read as truthy, because a token returning something
else is not described by the interface it claims to implement:

```python
from erc20_transfers import read_transfer_return

result = read_transfer_return(return_data)  # from the transfer's own call
result.raise_for_status()                   # TransferRejected on an explicit false
print(result.explain())
# the token returned nothing; it predates the finalised standard, so the call
# not reverting is the only success signal there is
```

A `false` return is the quiet case: the tokens did not move, the gas was spent,
and the receipt still carries status 1. `raise_for_status()` turns it into
`TransferRejected`; unreadable data raises `NonBooleanReturn`.

**A transfer that delivers less than it was given.** Fee-taking tokens deduct
on the way through, and the deduction appears in neither the call data nor the
receipt. The only honest source is the recipient's balance, read before the
transfer and again after it:

```python
from erc20_transfers import decode_uint256, encode_balance_of, measure_received

before = decode_uint256(eth_call(token, encode_balance_of(account=bob)))
# ... broadcast the transfer, wait for its receipt ...
after = decode_uint256(eth_call(token, encode_balance_of(account=bob)))

receipt = measure_received(sent=1_000_000, balance_before=before, balance_after=after)
receipt.raise_for_fee()  # FeeOnTransfer when short
print(receipt.explain())
# 950000 of 1000000 units arrived; the token kept 50000 (500.00 bps), so
# anything downstream that was promised 1000000 is short
```

Grossing an amount up so the net comes out exact is not offered: inverting a
fee schedule nobody published is guesswork, and the schedule can change between
blocks.

## Scope

Only the minimal ERC-20 surface is encoded — `transfer`, `transferFrom`,
`approve`, `allowance`, `balanceOf`, `decimals` — so no ABI file and no parser
for one is needed. Addresses may be given in any case; EIP-55 checksums are not
verified, since verifying them needs keccak-256 and the package has no
dependencies.

## License

MIT — see [LICENSE](LICENSE).

Maintained by [polycratia](https://polycratia.com).
