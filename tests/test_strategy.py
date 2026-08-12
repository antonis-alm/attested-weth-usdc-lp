import copy
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from almanak.framework.market.models import TokenBalance
from almanak.framework.market.testing import seeded
from almanak.framework.teardown import TeardownAssetPolicy
from strategy import (
    ATTESTATION,
    CHAIN,
    POOL_ADDRESS,
    PROTOCOL,
    TOKEN0_ADDRESS,
    TOKEN1_ADDRESS,
    AttestedWethUsdcLpStrategy,
)


@pytest.fixture
def config() -> dict:
    return json.loads((Path(__file__).parent.parent / "config.json").read_text())


@pytest.fixture
def strategy(config: dict) -> AttestedWethUsdcLpStrategy:
    return AttestedWethUsdcLpStrategy(
        config=config, chain=CHAIN, wallet_address="0x" + "1" * 40
    )


def market(*, price: Decimal = Decimal("2000"), weth: Decimal = Decimal("2"), usdc: Decimal = Decimal("5000")):
    snapshot = seeded(
        chain=CHAIN,
        wallet_address="0x" + "1" * 40,
        balances={
            TOKEN0_ADDRESS: TokenBalance(symbol=TOKEN0_ADDRESS, balance=weth, balance_usd=weth * price),
            TOKEN1_ADDRESS: TokenBalance(symbol=TOKEN1_ADDRESS, balance=usdc, balance_usd=usdc),
        },
    )
    snapshot.twap = lambda *args, **kwargs: SimpleNamespace(price=price)
    return snapshot


def test_exact_pool_entry_preserves_locked_target(strategy: AttestedWethUsdcLpStrategy):
    intent = strategy.decide(market())
    assert intent.intent_type.value == "LP_OPEN"
    assert intent.pool == POOL_ADDRESS
    assert intent.protocol == PROTOCOL
    assert intent.chain == CHAIN
    assert intent.max_slippage == Decimal("0.005")
    assert intent.require_two_sided_minimums is True
    assert intent.amount0 > 0 and intent.amount1 > 0


def test_entry_size_is_balance_proportional_and_exposure_capped(strategy: AttestedWethUsdcLpStrategy):
    price = Decimal("2000")
    weth_balance = Decimal("1")
    usdc_balance = Decimal("10000")
    intent = strategy.decide(market(price=price, weth=weth_balance, usdc=usdc_balance))
    total_value = weth_balance * price + usdc_balance
    assert intent.amount0 <= weth_balance * Decimal("0.95")
    assert intent.amount1 <= usdc_balance * Decimal("0.95")
    assert intent.amount0 * price + intent.amount1 <= total_value * Decimal("0.10")


def test_binding_mismatch_fails_closed(config: dict):
    invalid = copy.deepcopy(config)
    invalid["fee_tier"] = 3000
    strategy = AttestedWethUsdcLpStrategy(config=invalid, chain=CHAIN, wallet_address="0x" + "1" * 40)
    intent = strategy.decide(market())
    assert intent.intent_type.value == "HOLD"
    assert intent.reason.startswith("Binding validation failed:")


def test_stop_loss_closes_only_tracked_exact_nft(strategy: AttestedWethUsdcLpStrategy):
    strategy.load_persistent_state(
        {
            "position_id": "12345",
            "entry_price": "100",
            "range_lower": "90",
            "range_upper": "110",
            "position_binding": strategy._binding(),
        }
    )
    intent = strategy.decide(market(price=Decimal("90")))
    assert intent.intent_type.value == "LP_CLOSE"
    assert intent.position_id == "12345"
    assert intent.pool == POOL_ADDRESS
    assert intent.collect_fees is True
    assert intent.protocol == PROTOCOL
    assert intent.chain == CHAIN


def test_below_stop_loss_holds_without_rebalance_or_swap(strategy: AttestedWethUsdcLpStrategy):
    strategy.load_persistent_state(
        {
            "position_id": "12345",
            "entry_price": "100",
            "range_lower": "90",
            "range_upper": "110",
            "position_binding": strategy._binding(),
        }
    )
    intent = strategy.decide(market(price=Decimal("91")))
    assert intent.intent_type.value == "HOLD"


def test_teardown_is_exact_collecting_and_keeps_outputs(strategy: AttestedWethUsdcLpStrategy):
    strategy.load_persistent_state(
        {
            "position_id": "12345",
            "entry_price": "100",
            "range_lower": "90",
            "range_upper": "110",
            "position_binding": strategy._binding(),
        }
    )
    intents = strategy.generate_teardown_intents()
    assert len(intents) == 1
    assert intents[0].intent_type.value == "LP_CLOSE"
    assert intents[0].position_id == "12345"
    assert intents[0].pool == POOL_ADDRESS
    assert intents[0].collect_fees is True
    assert strategy.get_teardown_profile().preferred_asset_policy == TeardownAssetPolicy.KEEP_OUTPUTS


def test_attestation_is_immutable_and_visible_in_config(config: dict):
    assert config["attestation"] == ATTESTATION
