"""
python-backend/app/routers/deriv.py

Deriv trading router.
  Legacy endpoints (single-account scheduler, unchanged):
    GET  /deriv/status
    GET  /deriv/balance
    GET  /deriv/positions
    GET  /deriv/history?limit=10
    POST /deriv/scan
    POST /deriv/sell/{contract_id}
    GET  /deriv/summary

  New multi-account endpoints (DerivManager, semi-auto dashboard):
    GET  /deriv/portfolio?account=demo
    GET  /deriv/scan?account=demo&market=all       ← replaces POST /deriv/scan for dashboard
    GET  /deriv/scan/{symbol}?account=demo
    POST /deriv/trade                              ← semi-auto approval
    POST /deriv/close/{contract_id}               ← replaces POST /deriv/sell for dashboard
    GET  /deriv/contract/{contract_id}?account=demo
    GET  /deriv/symbols?market=synthetic_index&account=demo
"""

import logging
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import Optional

from app.services.deriv.client import get_manager
from app.services.deriv.algo import scan_all, analyse_symbol, ALL_SYMBOLS, SYNTHETIC_SYMBOLS, COMMODITY_SYMBOLS

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/deriv", tags=["deriv"])


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_deriv_trader():
    """Lazy import to avoid circular imports with scheduler."""
    try:
        from app.services.deriv.scheduler import get_deriv_trader
        return get_deriv_trader()
    except (ImportError, AttributeError):
        return None


def _manager_client(account: str):
    """Get a connected DerivManager client or raise 503."""
    mgr = get_manager()
    if not mgr.ready:
        raise HTTPException(503, "Deriv not connected. Set DERIV_APP_ID and DERIV_API_TOKEN_REAL/DEMO in .env")
    client = mgr.get_client(account)
    if not client or not client.connected:
        raise HTTPException(503, f"Deriv {account} account not connected.")
    return client


# ── Legacy endpoints (single-account scheduler) ───────────────────────────────

@router.get("/status")
async def deriv_status():
    """
    Connection status. Returns multi-account info from DerivManager
    when configured; falls back to single-account scheduler status.
    """
    mgr = get_manager()
    if mgr.ready:
        return mgr.status()

    # Fallback: original single-account scheduler
    trader = _get_deriv_trader()
    if not trader:
        return {"connected": False, "reason": "DERIV_API_TOKEN not set in .env"}
    if not trader.client.connected:
        return {"connected": False, "reason": "Client not connected"}
    acc = trader.client.account
    return {
        "connected":    True,
        "login_id":     acc.login_id if acc else None,
        "account_type": acc.account_type if acc else None,
        "balance":      acc.balance if acc else None,
        "currency":     acc.currency if acc else None,
    }


@router.get("/balance")
async def deriv_balance(account: str = Query("demo", json_schema_extra={"enum": ["real", "demo"]})):
    """Balance for one account."""
    # Try DerivManager first
    mgr = get_manager()
    if mgr.ready:
        client = _manager_client(account)
        bal = await client.get_balance()
        acc = client.account
        return {
            "loginid":  acc.login_id if acc else "",
            "currency": acc.currency if acc else "USD",
            "balance":  bal,
            "type":     acc.account_type if acc else "unknown",
        }

    # Fallback to scheduler
    trader = _get_deriv_trader()
    if not trader or not trader.client.connected:
        raise HTTPException(503, "Deriv not connected")
    balance = await trader.client.get_balance()
    return {"balance": balance, "currency": trader.client.account.currency}


@router.get("/positions")
async def deriv_positions():
    """Open positions via scheduler client (legacy)."""
    trader = _get_deriv_trader()
    if not trader or not trader.client.connected:
        raise HTTPException(503, "Deriv not connected")
    positions = await trader.client.get_open_contracts()
    return {
        "positions": [
            {
                "contract_id":   p.contract_id,
                "symbol":        p.symbol,
                "direction":     p.direction,
                "stake":         p.stake,
                "entry_price":   p.entry_price,
                "current_price": p.current_price,
                "profit":        p.profit,
                "status":        p.status,
            }
            for p in positions
        ]
    }


@router.get("/history")
async def deriv_history(
    account: str = Query("demo", json_schema_extra={"enum": ["real", "demo"]}),
    limit:   int = Query(25, ge=1, le=100),
):
    """Trade history (closed contracts)."""
    mgr = get_manager()
    if mgr.ready:
        client = _manager_client(account)
        trades = await client.get_profit_table(limit=limit)
    else:
        trader = _get_deriv_trader()
        if not trader or not trader.client.connected:
            raise HTTPException(503, "Deriv not connected")
        trades = await trader.client.get_profit_table(limit=limit)

    total_pnl = sum(
        float(t.get("sell_price", 0)) - float(t.get("buy_price", 0))
        for t in trades
    )
    wins = sum(
        1 for t in trades
        if float(t.get("sell_price", 0)) > float(t.get("buy_price", 0))
    )
    return {
        "account":   account,
        "trades":    trades,
        "count":     len(trades),
        "total_pnl": round(total_pnl, 2),
        "wins":      wins,
        "losses":    len(trades) - wins,
        "win_rate":  round(wins / len(trades), 3) if trades else 0,
    }


@router.post("/scan")
async def deriv_manual_scan_legacy():
    """
    Legacy POST /deriv/scan — runs scheduler's scan_all and places trades.
    Kept for backward compatibility. For the dashboard use GET /deriv/scan.
    """
    trader = _get_deriv_trader()
    if not trader:
        raise HTTPException(503, "DERIV_API_TOKEN not configured")
    if not trader.client.connected:
        ok, msg = await trader.start()
        if not ok:
            raise HTTPException(503, f"Connection failed: {msg}")
    results = await trader.run_scan()
    return {"trades_placed": len(results), "results": results}


@router.post("/sell/{contract_id}")
async def deriv_sell_legacy(contract_id: int):
    """Legacy sell endpoint — uses scheduler client."""
    trader = _get_deriv_trader()
    if not trader or not trader.client.connected:
        raise HTTPException(503, "Deriv not connected")
    ok, result = await trader.client.sell_contract(contract_id)
    if not ok:
        raise HTTPException(400, result.get("error"))
    return {"sold": True, "result": result}


@router.get("/summary")
async def deriv_summary():
    """Quick summary (scheduler client)."""
    trader = _get_deriv_trader()
    if not trader or not trader.client.connected:
        return {"connected": False}
    balance = await trader.client.get_balance()
    positions = await trader.client.get_open_contracts()
    total_pnl = sum(p.profit for p in positions)
    return {
        "connected":    True,
        "balance":      balance,
        "currency":     trader.client.account.currency,
        "open_trades":  len(positions),
        "total_pnl":    total_pnl,
        "trades_today": trader.daily_trades,
    }


# ── New multi-account endpoints (DerivManager) ────────────────────────────────

@router.get("/portfolio")
async def deriv_portfolio(account: str = Query("demo", json_schema_extra={"enum": ["real", "demo"]})):
    """Open positions for a specific account."""
    client = _manager_client(account)
    contracts = await client.get_portfolio()
    return {"account": account, "positions": contracts, "count": len(contracts)}


@router.get("/scan")
async def deriv_scan(
    account: str = Query("demo", json_schema_extra={"enum": ["real", "demo"]}),
    market:  str = Query("all",  json_schema_extra={"enum": ["all", "synthetic", "commodities"]}),
):
    """Signal scan on all instruments (or filtered by market). Used by dashboard."""
    client = _manager_client(account)

    if market == "synthetic":
        symbols = SYNTHETIC_SYMBOLS
    elif market == "commodities":
        symbols = COMMODITY_SYMBOLS
    else:
        symbols = ALL_SYMBOLS

    signals = await scan_all(client, symbols)
    return [s.to_dict() for s in signals]


@router.get("/scan/{symbol}")
async def deriv_scan_symbol(
    symbol:  str,
    account: str = Query("demo", json_schema_extra={"enum": ["real", "demo"]}),
):
    """Signal analysis for a single symbol."""
    client = _manager_client(account)
    sig = await analyse_symbol(client, symbol)
    return sig.to_dict()


@router.get("/symbols")
async def deriv_symbols(
    market:  str = Query("synthetic_index",
                         json_schema_extra={"enum": ["synthetic_index", "forex", "commodities", "cryptocurrency"]}),
    account: str = Query("demo", json_schema_extra={"enum": ["real", "demo"]}),
):
    client = _manager_client(account)
    symbols = await client.get_active_symbols(market)
    return {"market": market, "symbols": symbols, "count": len(symbols)}


class TradeRequest(BaseModel):
    symbol:      str
    direction:   str              # "up" or "down"
    stake:       float
    multiplier:  int = 10
    stop_loss:   Optional[float] = None
    take_profit: Optional[float] = None
    account:     str = "demo"    # "real" or "demo" — must be explicit for real money


@router.post("/trade")
async def deriv_place_trade(req: TradeRequest):
    """
    Place a multiplier contract on Deriv.
    Semi-auto: only called after the user clicks Approve in the dashboard.
    """
    if req.account == "real":
        logger.warning(
            f"REAL MONEY trade: {req.symbol} {req.direction} "
            f"stake={req.stake} multiplier={req.multiplier}x"
        )

    client = _manager_client(req.account)
    try:
        result = await client.buy_multiplier(
            symbol=req.symbol,
            direction=req.direction,
            stake=req.stake,
            multiplier=req.multiplier,
            stop_loss=req.stop_loss,
            take_profit=req.take_profit,
        )
        return {
            "status":      "placed",
            "account":     req.account,
            "contract_id": result.get("contract_id"),
            "longcode":    result.get("longcode"),
            "buy_price":   result.get("buy_price"),
            "payout":      result.get("payout"),
        }
    except RuntimeError as e:
        raise HTTPException(400, str(e))


class CloseRequest(BaseModel):
    account: str = "demo"


@router.post("/close/{contract_id}")
async def deriv_close_trade(contract_id: int, req: CloseRequest):
    """Close an open multiplier contract at market price."""
    client = _manager_client(req.account)
    ok, result = await client.sell_contract(contract_id)
    if not ok:
        raise HTTPException(400, result.get("error", "Close failed"))
    return {"status": "closed", "contract_id": contract_id, "sold_for": result.get("sold_for")}


@router.get("/contract/{contract_id}")
async def deriv_contract_details(
    contract_id: int,
    account:     str = Query("demo", json_schema_extra={"enum": ["real", "demo"]}),
):
    client = _manager_client(account)
    details = await client.get_contract_details(contract_id)
    return details