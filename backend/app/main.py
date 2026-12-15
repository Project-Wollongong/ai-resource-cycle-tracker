from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api.site_auth import SiteAuthMiddleware

from .api.routes import (
    admin,
    announcements,
    attention,
    backtest,
    config as config_routes,
    health,
    historical_analysis,
    positions,
    p3,
    projects,
    reports,
    signals,
    stocks,
    trade_reviews,
    today,
)
from .config import settings
from .database import SessionLocal, init_db
from .services.config_service import ensure_defaults
from .services.startup_refresh import start_startup_refresh


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with SessionLocal() as session:
        ensure_defaults(session)
    start_startup_refresh()
    scheduler = None
    if settings.enable_scheduler:
        from .scheduler import start_scheduler

        scheduler = start_scheduler()
    yield
    if scheduler is not None:
        scheduler.shutdown(wait=False)


app = FastAPI(title="AI Resource Cycle Tracker", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Added last so it runs first: every /api request must log in before
# reaching a route. CORS preflight and /api/health pass through.
app.add_middleware(SiteAuthMiddleware)

for module in (
    health,
    stocks,
    attention,
    signals,
    announcements,
    backtest,
    reports,
    historical_analysis,
    positions,
    projects,
    config_routes,
    admin,
    trade_reviews,
    p3,
    today,
):
    app.include_router(module.router, prefix="/api")
