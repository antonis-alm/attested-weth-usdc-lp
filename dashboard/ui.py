"""Read-only dashboard for the attested exact-pool WETH/USDC LP strategy."""

from __future__ import annotations

import json
from typing import Any

import streamlit as st
from almanak.framework.dashboard.templates import (
    LPDashboardConfig,
    prepare_lp_session_state,
    render_lp_dashboard,
)

CHAIN = "arbitrum"
CHAIN_ID = 42161
PROTOCOL = "uniswap_v3"
POOL_ADDRESS = "0xc6962004f452be9203591991d15f6b388e09e8d0"
FEE_TIER = 500
TOKEN0 = {"symbol": "WETH", "address": "0x82af49447d8a07e3bd95bd0d56f35241523fbab1"}
TOKEN1 = {"symbol": "USDC", "address": "0xaf88d065e77c8cc2239327c5edb3a432268e5831"}
ATTESTATION = {
    "pool": "4197d9d9b2e993737f8981f158e82fc4bea5a0376014ca2a67905918abe4a915",
    "tokens": "2c9de4cb7c222dbfe743ad49e2c71971e1ffb9b2b08cf73f34e2e8bb25bc2713",
    "source": "4260a8eef784f40d2233279b8cc48cd342ef7171f1c10a82403651cf22741f1e",
}

IMMUTABLE_BINDING = {
    "chain": CHAIN,
    "chain_id": CHAIN_ID,
    "protocol": PROTOCOL,
    "pool": POOL_ADDRESS,
    "fee_tier": FEE_TIER,
    "token0": TOKEN0,
    "token1": TOKEN1,
    "attestation": ATTESTATION,
}


def _binding_failures(strategy_config: dict[str, Any]) -> list[str]:
    """Return configuration values that disagree with the exact attestation."""
    return [
        key
        for key, expected in IMMUTABLE_BINDING.items()
        if strategy_config.get(key) != expected
    ]


def _value(value: Any, fallback: str = "—") -> str:
    return fallback if value is None or value == "" else str(value)


def _hold_reason(session_state: dict[str, Any]) -> str | None:
    for key in ("binding_failure", "hold_reason", "last_hold_reason", "last_intent_reason"):
        value = session_state.get(key)
        if value:
            return str(value)
    return None


def _render_binding(strategy_config: dict[str, Any]) -> None:
    st.subheader("Immutable exact-pool binding")
    st.caption("Read-only target. The dashboard never retargets a pool, changes assets, or submits swaps.")
    failures = _binding_failures(strategy_config)
    if failures:
        st.error("Binding mismatch in config: " + ", ".join(failures) + ". Strategy fails closed.")
    else:
        st.success("Config matches the immutable attested target.")

    st.code(
        json.dumps(
            {
                "chain": {"name": CHAIN, "id": CHAIN_ID},
                "protocol": PROTOCOL,
                "pool_address": POOL_ADDRESS,
                "fee_tier": FEE_TIER,
                "token0": TOKEN0,
                "token1": TOKEN1,
                "attestation": ATTESTATION,
            },
            indent=2,
        ),
        language="json",
    )


def _render_active_position(session_state: dict[str, Any]) -> None:
    st.subheader("Active exact-pool NFT and range")
    position_id = session_state.get("position_id") or session_state.get("current_position_id")
    columns = st.columns(4)
    columns[0].metric("Managed NFT", _value(position_id, "No active NFT"))
    columns[1].metric("Entry price", _value(session_state.get("entry_price"), "Not recorded"))
    columns[2].metric("Range lower", _value(session_state.get("range_lower"), "—"))
    columns[3].metric("Range upper", _value(session_state.get("range_upper"), "—"))
    st.caption(
        "Position status: "
        + ("in range" if session_state.get("in_range") is True else "out of range" if session_state.get("in_range") is False else "unconfirmed")
        + f" · current exact-pool price: {_value(session_state.get('current_price'), 'unavailable')}"
    )


def _render_risk_controls(strategy_config: dict[str, Any]) -> None:
    st.subheader("Read-only exposure and execution controls")
    columns = st.columns(4)
    columns[0].metric("Portfolio exposure cap", _value(strategy_config.get("portfolio_pct")))
    columns[1].metric("Balance utilization", _value(strategy_config.get("balance_utilization_pct")))
    columns[2].metric("Stop loss", _value(strategy_config.get("stop_loss_pct")))
    columns[3].metric("Maximum slippage", _value(strategy_config.get("max_slippage")))
    st.caption(
        "Range half-width: "
        + _value(strategy_config.get("range_half_width_pct"))
        + " · TWAP window: "
        + _value(strategy_config.get("twap_window_seconds"))
        + " seconds · two-sided minimums required"
    )


def _render_safety_outcomes(session_state: dict[str, Any]) -> None:
    st.subheader("Binding failures and exact-pool teardown")
    reason = _hold_reason(session_state)
    if reason:
        st.warning("Current hold / fail-closed reason: " + reason)
    else:
        st.success("No binding failure or hold reason is currently reported.")

    outcome = (
        session_state.get("manual_teardown_outcome")
        or session_state.get("teardown_outcome")
        or session_state.get("teardown_status")
    )
    position_id = session_state.get("position_id") or session_state.get("current_position_id")
    if outcome:
        st.info("Manual exact-pool teardown outcome: " + str(outcome))
    elif position_id:
        st.info("Manual exact-pool teardown is pending; it can close only this managed NFT against the attested pool.")
    else:
        st.info("Manual exact-pool teardown outcome: no managed NFT is currently recorded.")


def _lp_config() -> LPDashboardConfig:
    """Build the SDK LP template configuration from immutable addresses only."""
    return LPDashboardConfig(
        protocol=PROTOCOL,
        token0=TOKEN0["symbol"],
        token1=TOKEN1["symbol"],
        fee_tier="0.05%",
        chain=CHAIN,
        pool_address=POOL_ADDRESS,
        token0_address=TOKEN0["address"],
        token1_address=TOKEN1["address"],
    )


def render_custom_dashboard(
    deployment_id: str,
    strategy_config: dict[str, Any],
    api_client: Any,
    session_state: dict[str, Any],
) -> None:
    """Render immutable-binding controls followed by the SDK LP dashboard."""
    config = strategy_config if isinstance(strategy_config, dict) else {}
    state = session_state if isinstance(session_state, dict) else {}

    st.title("Attested Arbitrum Uniswap V3 WETH/USDC LP")
    _render_binding(config)
    _render_active_position(state)
    _render_risk_controls(config)
    _render_safety_outcomes(state)

    live_state = prepare_lp_session_state(
        api_client,
        session_state=state,
        config=_lp_config(),
        deployment_id=deployment_id,
    )
    render_lp_dashboard(deployment_id, config, live_state, _lp_config(), api_client=api_client)
