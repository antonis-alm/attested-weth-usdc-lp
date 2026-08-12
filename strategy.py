"""Locked exact-pool WETH/USDC Uniswap V3 LP strategy on Arbitrum."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from almanak.framework.intents import AnyIntent, Intent, IntentType
from almanak.framework.market import MarketSnapshot
from almanak.framework.strategies import IntentStrategy, almanak_strategy
from almanak.framework.teardown import (
    PositionInfo,
    PositionType,
    TeardownAssetPolicy,
    TeardownPositionSummary,
    TeardownProfile,
)

logger = logging.getLogger(__name__)

CHAIN = "arbitrum"
CHAIN_ID = 42161
PROTOCOL = "uniswap_v3"
POOL_ADDRESS = "0xc6962004f452be9203591991d15f6b388e09e8d0"
FEE_TIER = 500
TOKEN0_SYMBOL = "WETH"
TOKEN0_ADDRESS = "0x82af49447d8a07e3bd95bd0d56f35241523fbab1"
TOKEN1_SYMBOL = "USDC"
TOKEN1_ADDRESS = "0xaf88d065e77c8cc2239327c5edb3a432268e5831"
ATTESTATION = {
    "pool": "4197d9d9b2e993737f8981f158e82fc4bea5a0376014ca2a67905918abe4a915",
    "tokens": "2c9de4cb7c222dbfe743ad49e2c71971e1ffb9b2b08cf73f34e2e8bb25bc2713",
    "source": "4260a8eef784f40d2233279b8cc48cd342ef7171f1c10a82403651cf22741f1e",
}


def _decimal(value: Any, name: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a decimal") from exc
    if not parsed.is_finite():
        raise ValueError(f"{name} must be finite")
    return parsed


@almanak_strategy(
    name="attested_weth_usdc_lp",
    description="Locked exact-pool WETH/USDC Uniswap V3 LP with attested binding validation",
    version="1.0.0",
    author="Almanak",
    tags=["lp", "uniswap-v3", "arbitrum", "attested", "no-swap"],
    supported_chains=[CHAIN],
    supported_protocols=[PROTOCOL],
    intent_types=[IntentType.LP_OPEN, IntentType.LP_CLOSE, IntentType.HOLD],
    default_chain=CHAIN,
    quote_asset="USD",
)
class AttestedWethUsdcLpStrategy(IntentStrategy):
    """A single-position LP strategy whose venue and assets cannot be retargeted."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        def get_config(key: str, default: Any = None) -> Any:
            return self.config.get(key, default) if isinstance(self.config, dict) else getattr(self.config, key, default)

        self.portfolio_pct = _decimal(get_config("portfolio_pct", "0.10"), "portfolio_pct")
        self.balance_utilization_pct = _decimal(
            get_config("balance_utilization_pct", "0.95"), "balance_utilization_pct"
        )
        self.range_half_width_pct = _decimal(
            get_config("range_half_width_pct"), "range_half_width_pct"
        )
        self.stop_loss_pct = _decimal(get_config("stop_loss_pct", "0.10"), "stop_loss_pct")
        self.max_slippage = _decimal(get_config("max_slippage", "0.005"), "max_slippage")
        self.min_entry_value_pct_of_portfolio = _decimal(
            get_config("min_entry_value_pct_of_portfolio", "0.001"),
            "min_entry_value_pct_of_portfolio",
        )
        self.twap_window_seconds = int(get_config("twap_window_seconds", 300))
        self.force_action = str(get_config("force_action", "")).lower()
        raw_force_position_id = get_config("force_position_id")
        self.force_position_id = str(raw_force_position_id) if raw_force_position_id else None

        for name, value in (
            ("portfolio_pct", self.portfolio_pct),
            ("balance_utilization_pct", self.balance_utilization_pct),
            ("range_half_width_pct", self.range_half_width_pct),
            ("stop_loss_pct", self.stop_loss_pct),
            ("max_slippage", self.max_slippage),
            ("min_entry_value_pct_of_portfolio", self.min_entry_value_pct_of_portfolio),
        ):
            if not Decimal("0") < value < Decimal("1"):
                raise ValueError(f"{name} must be strictly between 0 and 1")
        if self.max_slippage >= self.range_half_width_pct:
            raise ValueError("max_slippage must be smaller than range_half_width_pct")
        if self.twap_window_seconds <= 0:
            raise ValueError("twap_window_seconds must be positive")

        self._position_id: str | None = None
        self._entry_price: Decimal | None = None
        self._range_lower: Decimal | None = None
        self._range_upper: Decimal | None = None
        self._position_binding: dict[str, Any] | None = None

    @staticmethod
    def _binding() -> dict[str, Any]:
        return {
            "chain": CHAIN,
            "chain_id": CHAIN_ID,
            "protocol": PROTOCOL,
            "pool": POOL_ADDRESS,
            "fee_tier": FEE_TIER,
            "token0": {"symbol": TOKEN0_SYMBOL, "address": TOKEN0_ADDRESS},
            "token1": {"symbol": TOKEN1_SYMBOL, "address": TOKEN1_ADDRESS},
            "attestation": ATTESTATION,
        }

    def _config_binding_error(self) -> str | None:
        config = self.config if isinstance(self.config, dict) else vars(self.config)
        expected = self._binding()
        checks = {
            "chain": expected["chain"],
            "chain_id": expected["chain_id"],
            "protocol": expected["protocol"],
            "pool": expected["pool"],
            "fee_tier": expected["fee_tier"],
            "attestation": expected["attestation"],
        }
        for key, value in checks.items():
            if config.get(key) != value:
                return f"config {key} does not match the immutable attested binding"
        for config_key, expected_token in (("token0", expected["token0"]), ("token1", expected["token1"])):
            if config.get(config_key) != expected_token:
                return f"config {config_key} does not match the immutable attested binding"
        return None

    def _validate_binding(self, market: MarketSnapshot) -> tuple[bool, str, Decimal | None]:
        if self.chain != CHAIN:
            return False, f"strategy chain is {self.chain!r}, expected {CHAIN!r}", None
        market_chain = getattr(market, "chain", CHAIN)
        if market_chain and str(market_chain).lower() != CHAIN:
            return False, f"market chain is {market_chain!r}, expected {CHAIN!r}", None
        config_error = self._config_binding_error()
        if config_error:
            return False, config_error, None
        try:
            envelope = market.twap(
                f"{TOKEN0_ADDRESS}/{TOKEN1_ADDRESS}",
                chain=CHAIN,
                window_seconds=self.twap_window_seconds,
                pool_address=POOL_ADDRESS,
                protocol=PROTOCOL,
            )
            price = _decimal(envelope.price, "exact-pool TWAP")
        except (AttributeError, InvalidOperation, KeyError, TypeError, ValueError) as exc:
            return False, f"exact target TWAP could not be confirmed: {exc}", None
        if price <= 0:
            return False, "exact target TWAP is non-positive", None
        return True, "", price

    def _hold_binding_failure(self, reason: str) -> Intent:
        return Intent.hold(reason=f"Binding validation failed: {reason}")

    def _create_open_intent(self, market: MarketSnapshot, price: Decimal) -> Intent:
        try:
            weth = market.balance(TOKEN0_ADDRESS, chain=CHAIN)
            usdc = market.balance(TOKEN1_ADDRESS, chain=CHAIN)
            weth_balance = _decimal(weth.balance, "WETH balance")
            usdc_balance = _decimal(usdc.balance, "USDC balance")
        except (AttributeError, InvalidOperation, KeyError, TypeError, ValueError) as exc:
            return Intent.hold(reason=f"Cannot confirm exact-token balances: {exc}")
        if weth_balance <= 0 or usdc_balance <= 0:
            return Intent.hold(reason="Both exact LP token balances must be positive")

        total_value = weth_balance * price + usdc_balance
        exposure_cap = total_value * self.portfolio_pct
        per_leg_cap = exposure_cap / Decimal("2")
        weth_amount = min(weth_balance * self.balance_utilization_pct, per_leg_cap / price)
        usdc_amount = min(usdc_balance * self.balance_utilization_pct, per_leg_cap)
        if weth_amount <= 0 or usdc_amount <= 0:
            return Intent.hold(reason="Balance-proportional LP size is non-positive")
        if (weth_amount * price + usdc_amount) < total_value * self.min_entry_value_pct_of_portfolio:
            return Intent.hold(reason="Balance-proportional LP size is below configured minimum")

        lower = price * (Decimal("1") - self.range_half_width_pct)
        upper = price * (Decimal("1") + self.range_half_width_pct)
        if not Decimal("0") < lower < price < upper:
            return Intent.hold(reason="Calculated exact-pool range is invalid")
        return Intent.lp_open(
            pool=POOL_ADDRESS,
            amount0=weth_amount,
            amount1=usdc_amount,
            range_lower=lower,
            range_upper=upper,
            protocol=PROTOCOL,
            chain=CHAIN,
            max_slippage=self.max_slippage,
            require_two_sided_minimums=True,
        )

    def _close_exact_position_intent(self, position_id: str) -> Intent:
        return Intent.lp_close(
            position_id=position_id,
            pool=POOL_ADDRESS,
            collect_fees=True,
            protocol=PROTOCOL,
            chain=CHAIN,
        )

    def _forced_intent(self, market: MarketSnapshot, price: Decimal) -> Intent:
        if self.force_action == "open":
            return self._create_open_intent(market, price)
        if self.force_action == "close":
            position_id = self.force_position_id or self._position_id
            if not position_id:
                return Intent.hold(reason="Close requested but no managed exact LP position exists")
            if self.force_position_id and self.force_position_id != self._position_id:
                return self._hold_binding_failure("force position is not the managed exact position")
            if self._position_binding != self._binding():
                return self._hold_binding_failure("persisted position binding mismatch")
            return self._close_exact_position_intent(position_id)
        return Intent.hold(reason=f"Unknown force_action: {self.force_action!r}")

    def decide(self, market: MarketSnapshot) -> Intent:
        valid, reason, price = self._validate_binding(market)
        if not valid:
            return self._hold_binding_failure(reason)
        assert price is not None
        if self.force_action:
            return self._forced_intent(market, price)

        if self._position_id is not None:
            if self._position_binding != self._binding():
                return self._hold_binding_failure("persisted position binding mismatch")
            if self._entry_price is None or self._entry_price <= 0:
                return Intent.hold(reason="Active exact LP position has no valid entry price")
            drawdown = (self._entry_price - price) / self._entry_price
            if drawdown >= self.stop_loss_pct:
                return self._close_exact_position_intent(self._position_id)
            return Intent.hold(reason=f"Exact LP position active; drawdown={drawdown:.2%}")

        return self._create_open_intent(market, price)

    def on_intent_executed(self, intent: Intent, success: bool, result: Any) -> None:
        if not success:
            return
        intent_type = getattr(getattr(intent, "intent_type", None), "value", None)
        if intent_type == "LP_OPEN":
            position_id = getattr(result, "position_id", None) if result else None
            if position_id is None:
                logger.error("Exact LP open succeeded but no position ID was returned")
                return
            self._position_id = str(position_id)
            self._entry_price = _decimal(getattr(intent, "range_lower"), "opened range lower") / (
                Decimal("1") - self.range_half_width_pct
            )
            self._range_lower = _decimal(getattr(intent, "range_lower"), "opened range lower")
            self._range_upper = _decimal(getattr(intent, "range_upper"), "opened range upper")
            self._position_binding = self._binding()
        elif intent_type == "LP_CLOSE" and getattr(intent, "position_id", None) == self._position_id:
            self._position_id = None
            self._entry_price = None
            self._range_lower = None
            self._range_upper = None
            self._position_binding = None

    def get_persistent_state(self) -> dict[str, Any]:
        return {
            "position_id": self._position_id,
            "entry_price": str(self._entry_price) if self._entry_price is not None else None,
            "range_lower": str(self._range_lower) if self._range_lower is not None else None,
            "range_upper": str(self._range_upper) if self._range_upper is not None else None,
            "position_binding": self._position_binding,
        }

    def load_persistent_state(self, state: dict[str, Any]) -> None:
        self._position_id = str(state["position_id"]) if state.get("position_id") is not None else None
        self._entry_price = _decimal(state["entry_price"], "entry_price") if state.get("entry_price") else None
        self._range_lower = _decimal(state["range_lower"], "range_lower") if state.get("range_lower") else None
        self._range_upper = _decimal(state["range_upper"], "range_upper") if state.get("range_upper") else None
        self._position_binding = state.get("position_binding")

    def get_open_positions(self) -> TeardownPositionSummary:
        positions: list[PositionInfo] = []
        if self._position_id is not None:
            positions.append(
                PositionInfo(
                    position_type=PositionType.LP,
                    position_id=self._position_id,
                    chain=CHAIN,
                    protocol=PROTOCOL,
                    value_usd=Decimal("0"),
                    details={
                        "pool": POOL_ADDRESS,
                        "fee_tier": FEE_TIER,
                        "token0": TOKEN0_ADDRESS,
                        "token1": TOKEN1_ADDRESS,
                        "attestation": ATTESTATION,
                        "value_usd_unknown": True,
                        "valuation_status": "no_path",
                    },
                    entry_price=self._entry_price,
                )
            )
        return TeardownPositionSummary(
            deployment_id=getattr(self, "deployment_id", "attested_weth_usdc_lp"),
            timestamp=datetime.now(UTC),
            positions=positions,
        )

    def generate_teardown_intents(self, mode: Any = None, market: MarketSnapshot | None = None) -> list[AnyIntent]:
        if self._position_id is None:
            return []
        if self._position_binding != self._binding():
            logger.error("Binding validation failed: refusing teardown of unverified position %s", self._position_id)
            return []
        return [self._close_exact_position_intent(self._position_id)]

    def get_teardown_profile(self) -> TeardownProfile:
        return TeardownProfile(
            natural_exit_assets=[TOKEN0_SYMBOL, TOKEN1_SYMBOL],
            original_entry_assets=[TOKEN0_SYMBOL, TOKEN1_SYMBOL],
            chains_involved=[CHAIN],
            has_lp_positions=True,
            preferred_asset_policy=TeardownAssetPolicy.KEEP_OUTPUTS,
        )

    def get_status(self) -> dict[str, Any]:
        return {
            "strategy": "attested_weth_usdc_lp",
            "chain": CHAIN,
            "pool": POOL_ADDRESS,
            "position_id": self._position_id,
            "entry_price": str(self._entry_price) if self._entry_price is not None else None,
            "attestation": ATTESTATION,
        }
