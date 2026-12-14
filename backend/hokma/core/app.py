"""Hokma FastAPI application."""
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request

from hokma import __version__
from hokma.agents.api import current_scheduler, router as agents_router
from hokma.connections.api import router as connections_router
from hokma.connections.runtime import shutdown as connections_shutdown
from hokma.core import identity, nativeprobe
from hokma.core.config import browser_host, dashboard_dist
from hokma.core.dashboard_static import DashboardFiles
from hokma.core.lifecycle import Lifecycle, WebSocketTracker
from hokma.core.native_api import router as native_router
from hokma.core.shutdown_api import router as shutdown_router, turns_running
from hokma.core.origin import TEST_HOSTS, LocalOnlyMiddleware, hosts_for_port
from hokma.db import vectors
from hokma.docs import folder_worker
from hokma.db.api import database_lifespan, router as database_router
from hokma import features_0031
from hokma.engines.api import router as engines_router
from hokma.engine.api import router as engine_router
from hokma.engine.conversations_api import router as conversations_router
from hokma.learn.api import router as learn_router
from hokma.permissions.api import router as permissions_router
from hokma.market.api import router as market_router
from hokma.market.ws import router as market_ws_router
from hokma.docs.api import router as docs_router
from hokma.library import model_download as library_model
from hokma.library.api import router as library_router
from hokma.broker.api import router as broker_router
from hokma.broker import nt8_bridge
from hokma.broker.nt8_api import router as nt8_router
from hokma.desks.api import router as desks_router
from hokma.projects.api import router as projects_router
from hokma.today.api import router as today_router
from hokma.rpc.ws import router as rpc_router
from hokma.schwab.routes import router as schwab_router
from hokma.setup import router as setup_router
from hokma.status.api import oauth_router, router as status_router
from hokma.terminal.api import router as terminal_router
from hokma.update.api import router as update_router
from hokma.verdict.api import router as verdict_router
from hokma.update.state import UpdateState
from hokma.voice.api import router as voice_router


def _permission_waiting() -> bool:
    """A permission question is waiting for an answer: that conversation is still work in progress."""
    from hokma.engine import api as engine_api

    engine = engine_api._engine
    return engine is not None and any(s.pending for s in list(engine.sessions.values()))


def agent_working() -> bool:
    """A chat turn, a permission waiting for an answer or a scheduled job is running right now."""
    if turns_running() > 0 or _permission_waiting():
        return True
    active = current_scheduler()
    return bool(active and active.running_ids())


def create_app(port: int | None = None, *, lifecycle: Lifecycle | None = None,
               auto_update_check: bool = False) -> FastAPI:
    """`port` is the one the server listens on: only 127.0.0.1:port and localhost:port are accepted as Host.
    Without it only the TestClient host is accepted, so a forgotten port fails closed.
    `auto_update_check` starts the automatic search for a new version (at start and every 24 hours); only the
    real engine turns it on."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from hokma.core import loopnoise

        loopnoise.install()                        # task 3779: a socket reset while a transport closes is not an error worth a traceback (always, not only in the real engine)
        if auto_update_check:
            # Task 3288: optional native code (sqlite-vec, the certificate store) is tried in a short child process first;
            # a child that dies leaves that part off and the start goes on. Later starts read the remembered answer.
            await asyncio.to_thread(nativeprobe.probe_startup)
        async with database_lifespan(app):
            from hokma.github_connect import flow as github_flow

            github_flow.token()                    # 0.0.38: an old all-repositories GitHub token is dropped at start-up
            checker = None
            if auto_update_check:
                from hokma.status.mcp_auth import start_legacy_cleanup, start_refresher
                from hokma.status.plugin_install import start_migration

                start_refresher()                  # remote MCP tokens, refreshed before they end
                start_legacy_cleanup()             # Claude's own copies of remote servers from 0.0.10-0.0.12
                from hokma.engines import service as engines_service

                engines_service.startup_check()    # engine.log: which engine will answer, and whether the saved one was replaced
                start_migration()                  # 0.0.20: plugins that were only written to the list get installed, once
                checker = asyncio.create_task(app.state.updates.auto_check_loop(lambda: app.state.db))
                vectors.prepare(app.state.db)      # picks and creates the vector store; a problem shows in the Library
                folder_worker.start_worker(get_db=lambda: app.state.db)   # the Library's single reading thread
                library_model.downloader().start()  # search model: background, resumable, nothing for the student to do
                await nt8_bridge.startup()          # NinjaTrader 8 AddOns: opens their own port (47651) and finds out the state of the membership in the background
                from hokma.desks import service as desks_service

                await asyncio.to_thread(desks_service.refresh_operate_alone, app.state.db)      # 1.8.18: a mandate that bans orders and a desk in level 2 are put in the way of operating alone
                await asyncio.to_thread(desks_service.refresh_claude_files, app.state.db)    # 1.8.17: the CLAUDE.md of the desks that still say "the order waits for the owner" (only where the old text is intact)
            try:
                yield
            finally:
                if checker is not None:
                    checker.cancel()
                    folder_worker.stop_worker()
                    library_model.downloader().stop()
                await nt8_bridge.shutdown()         # the AddOn sockets are closed with the reason before the connections
                await connections_shutdown()

    app = FastAPI(title="Hokma", version=__version__, lifespan=lifespan)  # opens app.state.db
    app.state.allowed_hosts = hosts_for_port(port, browser_host()) if port is not None else TEST_HOSTS
    app.state.lifecycle = lifecycle or Lifecycle()
    app.state.updates = UpdateState()
    app.add_middleware(LocalOnlyMiddleware)
    app.add_middleware(WebSocketTracker)

    @app.get("/health")
    def health() -> dict:
        """`busy` tells the desktop window to ask before closing: a chat turn or a scheduled job is running."""
        return {"status": "ok", "version": __version__, "busy": agent_working(), "native": nativeprobe.summary()}

    @app.get(identity.ROUTE)
    def engine_proof(request: Request, nonce: str = Query(default="")) -> dict:
        """Proof that this is the engine of this installation (see `identity.py`). Answers only on the numeric
        loopback address, which is where `hokma start` asks; nothing secret is in the answer."""
        server = request.scope.get("server")
        if not identity.NONCE_PATTERN.fullmatch(nonce) or not server or request.headers.get("host") != f"127.0.0.1:{server[1]}":
            raise HTTPException(status_code=404)
        return {"proof": identity.proof(nonce, int(server[1]))}

    app.include_router(rpc_router)
    app.include_router(update_router)
    app.include_router(shutdown_router)
    app.include_router(native_router)
    app.include_router(database_router)
    app.include_router(voice_router)
    app.include_router(engine_router)
    app.include_router(engines_router)
    app.include_router(projects_router)
    app.include_router(desks_router)
    app.include_router(broker_router)
    app.include_router(nt8_router)
    app.include_router(today_router)
    app.include_router(library_router)
    app.include_router(docs_router)
    app.include_router(setup_router)
    app.include_router(terminal_router)
    app.include_router(conversations_router)
    app.include_router(status_router)
    app.include_router(oauth_router)
    app.include_router(learn_router)
    app.include_router(market_router)
    app.include_router(market_ws_router)
    app.include_router(connections_router)
    app.include_router(schwab_router)
    app.include_router(agents_router)
    app.include_router(permissions_router)
    app.include_router(verdict_router)
    features_0031.attach(app, agent_working)

    dist = dashboard_dist()
    if dist.is_dir():
        app.mount("/", DashboardFiles(directory=dist, html=True), name="dashboard")
    return app
