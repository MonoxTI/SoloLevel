import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.db.database import init_db
import app.models  # noqa: F401
from app.routers import (
    goals, net_worth, transactions, users, daily_goals,
    finance, trading, forex, insights, forex_debug, notes_todos,
    businesses,
)
from app.routers import deriv as deriv_router           # ← NEW
from app.services.deriv.client import get_manager       # ← NEW
from app.services.ml.scheduler import add_ml_jobs
from app.services.miss_scheduler import add_miss_penalty_job

logger = logging.getLogger(__name__)


async def telegram_notify(message: str):
    import os
    node_url = os.getenv("NODE_BACKEND_URL", "http://localhost:3001")
    try:
        async with httpx.AsyncClient() as client:
            await client.post(f"{node_url}/notify", json={"message": message}, timeout=5)
    except Exception as e:
        logger.warning(f"Telegram notify failed: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    print("✅ Database tables ready")

    # ── Deriv startup ──────────────────────────────────────────────────────────
    deriv_mgr = get_manager()
    await deriv_mgr.startup()
    if deriv_mgr.ready:
        status = deriv_mgr.status()
        accounts = list(status["accounts"].keys())
        print(f"✅ Deriv connected: {accounts}")
    else:
        print("ℹ️  Deriv manager not configured — set DERIV_APP_ID + tokens in .env")

    # ── Also try single-account scheduler (optional, for auto-trading) ─────────
    try:
        from app.services.deriv.scheduler import get_deriv_trader
        trader = get_deriv_trader()
        if trader:
            ok, msg = await trader.start()
            if ok:
                print(f"✅ Deriv scheduler started: {msg}")
            else:
                print(f"ℹ️  Deriv scheduler not started: {msg}")
    except (ImportError, AttributeError):
        pass  # scheduler not wired up yet, that's fine

    # ── ML + miss-penalty scheduler ────────────────────────────────────────────
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    scheduler = AsyncIOScheduler(timezone="Africa/Johannesburg")
    add_ml_jobs(scheduler)
    add_miss_penalty_job(scheduler)
    scheduler.start()
    print("✅ ML + miss-penalty schedulers started")

    yield

    # ── Shutdown ───────────────────────────────────────────────────────────────
    await deriv_mgr.shutdown()
    scheduler.shutdown()


app = FastAPI(title="Monox Finance API", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(users.router)
app.include_router(transactions.router)
app.include_router(goals.router)
app.include_router(net_worth.router)
app.include_router(daily_goals.router)
app.include_router(finance.router)
app.include_router(trading.router)
app.include_router(forex.router)
app.include_router(insights.router)
app.include_router(forex_debug.router)
app.include_router(notes_todos.router)
app.include_router(businesses.router)
app.include_router(deriv_router.router)   # ← NEW


@app.get("/health")
async def health():
    return {"status": "ok", "service": "monox-finance-api", "version": "2.0.0"}