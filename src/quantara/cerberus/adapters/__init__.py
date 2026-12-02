"""CERBERUS broker adapter layer (Phase 6 M5 / ADR-21, ADR-25)."""

from __future__ import annotations

from quantara.cerberus.adapters.coinbase import (
    CoinbaseSandboxAdapter,
    CoinbaseSandboxConfig,
    HttpTransportProtocol,
    MockHttpTransport,
)
from quantara.cerberus.adapters.ctrader import (
    CTraderAdapter,
    CTraderAdapterConfig,
    CTraderTransportProtocol,
    MockCTraderTransport,
)
from quantara.cerberus.adapters.ctrader_transport import (
    CTraderTLSTransport,
    ProtoMessage,
)
from quantara.cerberus.adapters.mt5 import (
    HttpMT5Transport,
    MetaTrader5Adapter,
    MetaTrader5AdapterConfig,
    MockMT5Transport,
)
from quantara.cerberus.adapters.protocol import (
    BrokerAdapter,
    BrokerBalance,
    BrokerCancelAck,
    BrokerOrderAck,
    BrokerOrderState,
    BrokerOrderStatus,
    BrokerPosition,
)
from quantara.cerberus.adapters.simulated import (
    SimulatedExecutionConfig,
    SimulatedMarketQuote,
    SimulatedPaperAdapter,
)

__all__ = [
    "BrokerAdapter",
    "BrokerOrderState",
    "BrokerOrderAck",
    "BrokerCancelAck",
    "BrokerOrderStatus",
    "BrokerPosition",
    "BrokerBalance",
    "SimulatedExecutionConfig",
    "SimulatedMarketQuote",
    "SimulatedPaperAdapter",
    "CoinbaseSandboxConfig",
    "CoinbaseSandboxAdapter",
    "CTraderAdapter",
    "CTraderAdapterConfig",
    "CTraderTransportProtocol",
    "CTraderTLSTransport",
    "ProtoMessage",
    "MetaTrader5Adapter",
    "MetaTrader5AdapterConfig",
    "MockMT5Transport",
    "HttpMT5Transport",
    "HttpTransportProtocol",
    "MockCTraderTransport",
    "MockHttpTransport",
]
