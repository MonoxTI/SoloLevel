"""
python-backend/app/services/deriv/client.py

Deriv WebSocket API client.
Handles connection, authentication, tick subscriptions, and order placement
for the Deriv trading platform (single-account and dual real/demo manager).

Env vars:
  DERIV_APP_ID           – your app ID from https://developers.deriv.com
  DERIV_API_TOKEN_REAL   – real-money account API token
  DERIV_API_TOKEN_DEMO   – demo account API token

Volatility indices (synthetic indices) are available 24/7 — no market hours.
"""

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from typing import Optional, Callable

import websockets

logger = logging.getLogger(__name__)

DERIV_WS_URL = "wss://ws.binaryws.com/websockets/v3?app_id={app_id}"

# Default app ID (override with DERIV_APP_ID env var)
_DEFAULT_APP_ID = "1089"

# Deriv synthetic index symbols
SYNTHETIC_SYMBOLS = {
    "R_10":  "Volatility 10 Index",
    "R_25":  "Volatility 25 Index",
    "R_50":  "Volatility 50 Index",
    "R_75":  "Volatility 75 Index",
    "R_100": "Volatility 100 Index",
}


@dataclass
class DerivPosition:
    contract_id: int
    symbol: str
    direction: str        # BUY | SELL (mapped from CALL/PUT/MULTUP/MULTDOWN)
    stake: float
    entry_price: float
    current_price: float
    profit: float
    expiry: str
    status: str           # open | closed | sold


@dataclass
class DerivAccount:
    balance: float
    currency: str
    login_id: str
    account_type: str
    is_virtual: bool


class DerivClient:
    """
    Async Deriv WebSocket client. One instance per account token.
    Compatible with both the original single-account scheduler usage
    and the new DerivManager dual-account usage.
    """

    def __init__(self, api_token: str, app_id: str = _DEFAULT_APP_ID, label: str = "account"):
        self.api_token = api_token          # original attribute name (scheduler compat)
        self.token = api_token              # alias used by DerivManager
        self.app_id = app_id
        self.label = label
        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self._ws = None                     # alias used internally
        self._connected = False
        self.authorized = False
        self._req_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._tick_callbacks: dict[str, list[Callable]] = {}
        self._subscriptions: dict[str, Callable] = {}
        self._listen_task: Optional[asyncio.Task] = None
        self.account: Optional[DerivAccount] = None
        self._account_info: dict = {}
        self._lock = asyncio.Lock()

    # ── Connection ────────────────────────────────────────────────────────────

    async def connect(self) -> tuple[bool, str]:
        """Connect and authenticate. Returns (success, message)."""
        url = DERIV_WS_URL.format(app_id=self.app_id)
        try:
            self.ws = await websockets.connect(
                url,
                ping_interval=30,
                ping_timeout=10,
            )
            self._ws = self.ws
            self._connected = True
            self._listen_task = asyncio.create_task(self._listen())
            logger.info(f"[{self.label}] WebSocket connected to Deriv")

            # Authenticate
            resp = await self._send({"authorize": self.api_token})
            if "error" in resp:
                self._connected = False
                return False, f"Auth failed: {resp['error']['message']}"

            auth = resp["authorize"]
            self._account_info = auth
            self.authorized = True
            self.account = DerivAccount(
                balance=auth.get("balance", 0),
                currency=auth.get("currency", "USD"),
                login_id=auth.get("loginid", ""),
                account_type="virtual" if auth.get("is_virtual") else "real",
                is_virtual=bool(auth.get("is_virtual")),
            )
            logger.info(
                f"[{self.label}] Authorized: {self.account.login_id} "
                f"({self.account.account_type}) "
                f"balance={self.account.balance} {self.account.currency}"
            )
            return True, f"Connected as {self.account.login_id}"

        except Exception as e:
            self._connected = False
            logger.error(f"[{self.label}] Connect failed: {e}")
            return False, str(e)

    async def disconnect(self):
        self._connected = False
        self.authorized = False
        if self._listen_task:
            self._listen_task.cancel()
        if self.ws:
            await self.ws.close()
        logger.info(f"[{self.label}] Disconnected from Deriv")

    @property
    def connected(self) -> bool:
        return self._connected

    # ── Low-level send / receive ──────────────────────────────────────────────

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def _send(self, payload: dict, timeout: float = 15.0) -> dict:
        async with self._lock:
            req_id = self._next_id()
            payload["req_id"] = req_id
            future: asyncio.Future = asyncio.get_event_loop().create_future()
            self._pending[req_id] = future
            await self.ws.send(json.dumps(payload))
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            raise TimeoutError(f"[{self.label}] Deriv API timeout: {list(payload.keys())}")

    async def _listen(self):
        """Background listener — routes responses to pending futures or tick callbacks."""
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                req_id = msg.get("req_id")

                # Route to pending request
                if req_id and req_id in self._pending:
                    self._pending.pop(req_id).set_result(msg)
                    continue

                # Route tick updates
                msg_type = msg.get("msg_type")
                if msg_type == "tick":
                    symbol = msg["tick"]["symbol"]
                    for cb in self._tick_callbacks.get(symbol, []):
                        try:
                            cb(msg["tick"])
                        except Exception as e:
                            logger.warning(f"[{self.label}] Tick callback error: {e}")

                # Subscription callbacks (for DerivManager usage)
                sub_id = msg.get("subscription", {}).get("id")
                if sub_id and sub_id in self._subscriptions:
                    try:
                        self._subscriptions[sub_id](msg)
                    except Exception as e:
                        logger.warning(f"[{self.label}] Subscription callback error: {e}")

        except websockets.exceptions.ConnectionClosed:
            self._connected = False
            logger.warning(f"[{self.label}] WebSocket closed")
        except Exception as e:
            self._connected = False
            logger.error(f"[{self.label}] recv_loop error: {e}")

    # ── Market data ───────────────────────────────────────────────────────────

    async def get_tick(self, symbol: str) -> dict:
        """Get the latest tick (current price) for a symbol."""
        resp = await self._send({"ticks": symbol, "subscribe": 0})
        if "error" in resp:
            raise ValueError(resp["error"]["message"])
        return resp["tick"]

    # Alias used by DerivManager / algo
    async def get_ticks(self, symbol: str) -> dict:
        return await self.get_tick(symbol)

    async def get_candles(self, symbol: str, granularity: int = 3600, count: int = 120) -> list[dict]:
        """
        Fetch historical OHLC candles.
        granularity: seconds per candle (3600=1h, 14400=4h, 86400=1d)
        """
        resp = await self._send({
            "ticks_history": symbol,
            "adjust_start_time": 1,
            "count": count,
            "end": "latest",
            "granularity": granularity,
            "style": "candles",
        })
        if "error" in resp:
            raise ValueError(resp["error"]["message"])
        return resp.get("candles", [])

    def subscribe_ticks(self, symbol: str, callback: Callable):
        """Subscribe to live tick updates for a symbol."""
        if symbol not in self._tick_callbacks:
            self._tick_callbacks[symbol] = []
            asyncio.create_task(self._subscribe_ticks(symbol))
        self._tick_callbacks[symbol].append(callback)

    async def _subscribe_ticks(self, symbol: str):
        await self._send({"ticks": symbol, "subscribe": 1})

    async def get_active_symbols(self, market: str = "synthetic_index") -> list[dict]:
        resp = await self._send({"active_symbols": "brief", "product_type": "basic"})
        if resp.get("error"):
            return []
        symbols = resp.get("active_symbols", [])
        return [s for s in symbols if s.get("market") == market]

    # ── Account ───────────────────────────────────────────────────────────────

    async def get_balance(self) -> float:
        """Get current account balance (returns float, updates self.account)."""
        resp = await self._send({"balance": 1, "subscribe": 0})
        if "error" in resp:
            raise ValueError(resp["error"]["message"])
        balance = resp["balance"]["balance"]
        if self.account:
            self.account.balance = balance
        return balance

    async def get_portfolio(self) -> list[dict]:
        """Open contracts as raw dicts (used by DerivManager / router)."""
        resp = await self._send({"portfolio": 1})
        if resp.get("error"):
            return []
        return resp.get("portfolio", {}).get("contracts", [])

    async def get_open_contracts(self) -> list[DerivPosition]:
        """Open contracts as DerivPosition objects (used by scheduler)."""
        resp = await self._send({"portfolio": 1})
        if "error" in resp:
            return []
        positions = []
        for c in resp.get("portfolio", {}).get("contracts", []):
            ct = c.get("contract_type", "")
            if ct in ("CALL", "CALLE", "MULTUP"):
                direction = "BUY"
            else:
                direction = "SELL"
            positions.append(DerivPosition(
                contract_id=c["contract_id"],
                symbol=c["symbol"],
                direction=direction,
                stake=c.get("buy_price", 0),
                entry_price=c.get("purchase_price", 0),
                current_price=c.get("bid_price", 0),
                profit=c.get("profit", 0),
                expiry=c.get("expiry_time", ""),
                status="open",
            ))
        return positions

    async def get_profit_table(self, limit: int = 25) -> list[dict]:
        """Closed contracts / trade history."""
        resp = await self._send({
            "profit_table": 1,
            "description": 1,
            "limit": limit,
            "sort": "DESC",
        })
        if resp.get("error"):
            return []
        return resp.get("profit_table", {}).get("transactions", [])

    async def get_contract_details(self, contract_id: int) -> dict:
        resp = await self._send({"proposal_open_contract": 1, "contract_id": contract_id})
        if resp.get("error"):
            return {}
        return resp.get("proposal_open_contract", {})

    # ── Trading ───────────────────────────────────────────────────────────────

    async def place_trade(
        self,
        symbol: str,
        direction: str,           # "BUY" | "SELL"
        stake: float,
        duration: int = 5,
        duration_unit: str = "m",  # t=ticks, s=seconds, m=minutes, h=hours, d=days
        barrier: Optional[str] = None,
    ) -> tuple[bool, dict]:
        """
        Place a binary contract (CALL/PUT).
        Used by the existing scheduler. Returns (success, result_dict).
        """
        contract_type = "CALL" if direction == "BUY" else "PUT"
        currency = self.account.currency if self.account else "USD"

        proposal_payload = {
            "proposal": 1,
            "amount": stake,
            "basis": "stake",
            "contract_type": contract_type,
            "currency": currency,
            "duration": duration,
            "duration_unit": duration_unit,
            "symbol": symbol,
        }
        if barrier:
            proposal_payload["barrier"] = barrier

        try:
            proposal = await self._send(proposal_payload)
            if "error" in proposal:
                return False, {"error": proposal["error"]["message"]}

            proposal_id = proposal["proposal"]["id"]
            payout = proposal["proposal"]["payout"]
            ask_price = proposal["proposal"]["ask_price"]

            buy_resp = await self._send({"buy": proposal_id, "price": ask_price})
            if "error" in buy_resp:
                return False, {"error": buy_resp["error"]["message"]}

            contract = buy_resp["buy"]
            logger.info(
                f"[{self.label}] Trade placed: {direction} {symbol} "
                f"stake={stake} contract_id={contract['contract_id']}"
            )
            return True, {
                "contract_id":    contract["contract_id"],
                "symbol":         symbol,
                "direction":      direction,
                "contract_type":  contract_type,
                "stake":          stake,
                "payout":         payout,
                "entry_price":    contract.get("start_spot", 0),
                "transaction_id": contract.get("transaction_id", 0),
            }
        except Exception as e:
            logger.error(f"[{self.label}] Trade placement error: {e}")
            return False, {"error": str(e)}

    async def buy_multiplier(
        self,
        symbol: str,
        direction: str,       # "up" or "down"
        stake: float,
        multiplier: int = 10,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
    ) -> dict:
        """
        Multiplier contract — CFD-equivalent on Deriv.
        MULTUP = long (up), MULTDOWN = short (down).
        Used by the new semi-auto dashboard flow.
        """
        contract_type = "MULTUP" if direction == "up" else "MULTDOWN"
        currency = self.account.currency if self.account else "USD"
        params: dict = {
            "symbol": symbol,
            "contract_type": contract_type,
            "currency": currency,
            "basis": "stake",
            "amount": stake,
            "multiplier": multiplier,
        }
        if stop_loss is not None:
            params.setdefault("limit_order", {})
            params["limit_order"]["stop_loss"] = {
                "order_type": "stop_loss",
                "order_amount": stop_loss,
            }
        if take_profit is not None:
            params.setdefault("limit_order", {})
            params["limit_order"]["take_profit"] = {
                "order_type": "take_profit",
                "order_amount": take_profit,
            }

        resp = await self._send({"buy": "1", "price": stake, "parameters": params})
        if resp.get("error"):
            raise RuntimeError(resp["error"]["message"])
        return resp.get("buy", {})

    async def sell_contract(self, contract_id: int, price: float = 0) -> tuple[bool, dict]:
        """
        Close / sell an open contract at market price.
        Returns (success, result_dict) — compatible with both scheduler and router.
        """
        resp = await self._send({"sell": contract_id, "price": price})
        if "error" in resp:
            return False, {"error": resp["error"]["message"]}
        return True, resp.get("sell", {})


# ── DerivManager: dual real/demo account holder ───────────────────────────────

class DerivManager:
    """
    Holds one DerivClient per account (real + demo).
    Used by the new router and algo. The scheduler continues to use
    get_deriv_trader() directly and is unaffected.
    """

    def __init__(self):
        self.app_id = os.getenv("DERIV_APP_ID", _DEFAULT_APP_ID)
        self._clients: dict[str, DerivClient] = {}
        self._ready = False

    async def startup(self):
        tokens = {
            "real": os.getenv("DERIV_API_TOKEN_REAL", ""),
            "demo": os.getenv("DERIV_API_TOKEN_DEMO", ""),
        }
        for label, token in tokens.items():
            if not token:
                logger.info(f"DERIV_API_TOKEN_{label.upper()} not set — skipping {label} account")
                continue
            client = DerivClient(api_token=token, app_id=self.app_id, label=label)
            ok, msg = await client.connect()
            if ok:
                self._clients[label] = client
                logger.info(f"DerivManager: {label} connected — {msg}")
            else:
                logger.warning(f"DerivManager: {label} failed — {msg}")

        self._ready = bool(self._clients)

    async def shutdown(self):
        for c in self._clients.values():
            await c.disconnect()
        self._clients.clear()
        self._ready = False

    @property
    def ready(self) -> bool:
        return self._ready

    def get_client(self, account: str = "demo") -> Optional[DerivClient]:
        return self._clients.get(account)

    def status(self) -> dict:
        result: dict = {"app_id": self.app_id, "accounts": {}}
        for label, client in self._clients.items():
            acc = client.account
            result["accounts"][label] = {
                "connected":    client.connected,
                "loginid":      acc.login_id if acc else "",
                "balance":      acc.balance if acc else 0.0,
                "currency":     acc.currency if acc else "USD",
                "account_type": acc.account_type if acc else "unknown",
            }
        return result


# ── Singletons ────────────────────────────────────────────────────────────────

_manager: Optional[DerivManager] = None


def get_manager() -> DerivManager:
    global _manager
    if _manager is None:
        _manager = DerivManager()
    return _manager