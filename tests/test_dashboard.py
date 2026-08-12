"""Dashboard tests without requiring the optional Streamlit runtime."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any


class _StreamlitRecorder(ModuleType):
    def __init__(self) -> None:
        super().__init__("streamlit")
        self.calls: list[tuple[str, Any]] = []

    def title(self, value: str) -> None:
        self.calls.append(("title", value))

    def subheader(self, value: str) -> None:
        self.calls.append(("subheader", value))

    def caption(self, value: str) -> None:
        self.calls.append(("caption", value))

    def code(self, value: str, **kwargs: Any) -> None:
        self.calls.append(("code", value))

    def success(self, value: str) -> None:
        self.calls.append(("success", value))

    def error(self, value: str) -> None:
        self.calls.append(("error", value))

    def warning(self, value: str) -> None:
        self.calls.append(("warning", value))

    def info(self, value: str) -> None:
        self.calls.append(("info", value))

    def columns(self, count: int) -> list["_StreamlitRecorder"]:
        return [self] * count

    def metric(self, label: str, value: str) -> None:
        self.calls.append(("metric", (label, value)))


def _load_dashboard(monkeypatch: Any) -> tuple[ModuleType, _StreamlitRecorder, dict[str, Any]]:
    streamlit = _StreamlitRecorder()
    calls: dict[str, Any] = {}
    templates = ModuleType("almanak.framework.dashboard.templates")

    class LPDashboardConfig:
        def __init__(self, **kwargs: Any) -> None:
            self.__dict__.update(kwargs)

    def prepare(api_client: Any, **kwargs: Any) -> dict[str, Any]:
        calls["prepare"] = {"api_client": api_client, **kwargs}
        return dict(kwargs["session_state"])

    def render(*args: Any, **kwargs: Any) -> None:
        calls["render"] = {"args": args, "kwargs": kwargs}

    templates.LPDashboardConfig = LPDashboardConfig
    templates.prepare_lp_session_state = prepare
    templates.render_lp_dashboard = render
    monkeypatch.setitem(sys.modules, "streamlit", streamlit)
    monkeypatch.setitem(sys.modules, "almanak.framework.dashboard.templates", templates)

    path = Path(__file__).parent.parent / "dashboard" / "ui.py"
    spec = importlib.util.spec_from_file_location("dashboard_ui_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module, streamlit, calls


def test_lp_template_config_is_pinned_to_attested_addresses(monkeypatch: Any) -> None:
    dashboard, _, _ = _load_dashboard(monkeypatch)

    config = dashboard._lp_config()

    assert config.protocol == "uniswap_v3"
    assert config.chain == "arbitrum"
    assert config.pool_address == "0xc6962004f452be9203591991d15f6b388e09e8d0"
    assert config.token0_address == "0x82af49447d8a07e3bd95bd0d56f35241523fbab1"
    assert config.token1_address == "0xaf88d065e77c8cc2239327c5edb3a432268e5831"
    assert dashboard._binding_failures(dict(dashboard.IMMUTABLE_BINDING)) == []


def test_dashboard_surfaces_binding_hold_and_exact_teardown(monkeypatch: Any) -> None:
    dashboard, streamlit, calls = _load_dashboard(monkeypatch)
    config = dict(dashboard.IMMUTABLE_BINDING)
    config.update({
        "portfolio_pct": "0.10",
        "balance_utilization_pct": "0.95",
        "stop_loss_pct": "0.10",
        "max_slippage": "0.005",
        "range_half_width_pct": "0.10",
        "twap_window_seconds": 300,
        "fee_tier": 3000,
    })
    state = {
        "position_id": "12345",
        "entry_price": "2000",
        "range_lower": "1800",
        "range_upper": "2200",
        "in_range": True,
        "current_price": "2010",
        "hold_reason": "Binding validation failed: persisted position binding mismatch",
        "manual_teardown_outcome": "closed NFT 12345; fees collected",
    }

    dashboard.render_custom_dashboard("deployment-1", config, SimpleNamespace(), state)

    messages = [value for _, value in streamlit.calls if isinstance(value, str)]
    assert any("Binding mismatch in config: fee_tier" in value for value in messages)
    assert any("persisted position binding mismatch" in value for value in messages)
    assert any("closed NFT 12345; fees collected" in value for value in messages)
    assert ("title", "Attested Arbitrum Uniswap V3 WETH/USDC LP") in streamlit.calls
    assert calls["prepare"]["config"].pool_address == dashboard.POOL_ADDRESS
    assert calls["render"]["args"][3].token1_address == dashboard.TOKEN1["address"]
