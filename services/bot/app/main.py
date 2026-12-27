"""Application wiring: config, store, clients, handlers and polling."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from telegram import Update
from telegram.error import Conflict, InvalidToken
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app import texts
from app.agent.handlers import AG_PATTERN, agent_callback, new_chat_command
from app.agent.setup import build_agent
from app.ai.commands import model_command
from app.ai.openrouter import OpenRouterRouter
from app.capture.delete import (
    DELETE_FLOW_PATTERN,
    LAST_PATTERN,
    delete_callback,
    delete_flow_callback,
    last_callback,
    last_handler,
    undo_handler,
)
from app.capture.handlers import RETRY_CALLBACK_PREFIX, catat_command
from app.capture.links import LinkReader, SystemResolver
from app.capture.providers import OpenRouterTranscriber, OpenRouterVisionReader
from app.capture.retry import retry_callback
from app.capture.service import CaptureQueue, CaptureService, telegram_downloader
from app.clock import SystemClock
from app.dispatch import dispatch
from app.config import Settings, load_settings
from app.lms.client import MoodleClient
from app.lms.docs import LmsDocsWriter
from app.lms.commands import jadwal_command, lms_command, materi_command, tugas_command
from app.lms.schedule_source import (
    MergeScheduleSource,
    FileScheduleSource,
    PayloadScheduleSource,
)
from app.lms.store import LmsStore
from app.lms.sync import LmsSync
from app.uploads.folder_ensurer import DriveFolderEnsurer
from app.logging_setup import setup_logging
from app.media.service import build_worker
from app.memory.ask import ask_command
from app.memory.followup import selesai_command
from app.memory.hindsight import HindsightReader
from app.memory.session_ui import AQ_PATTERN, session_callback
from app.monitor.status import status_command
from app.routines.engine import RoutineEngine
from app.routines.handlers import routine_callback, routine_command
from app.routines.repo import RoutineRepo
from app.routines.runner import RoutineRunner
from app.routines.seed import seed_default_routines
from app.scheduler import build_scheduler
from app.security import register_gate
from app.store import LOCAL_TZ, Store
from app.study.courses import matkul_callback, matkul_command
from app.study.refresher import (
    BOT_DATA_CHAT_ID,
    jawab_command,
    quiz_command,
    refresher_command,
)
from app.ui import (  # noqa: F401 - imported so screens and prompt handlers register
    ask_ui,
    capture_ui,
    home,
    lms_hub,
    routines_screen,
    status_hub,
    study_hub,
)
from app.ui import prompts
from app.ui.home import (
    help_command,
    menu_command,
    register_bot_commands,
    start_command,
    unknown_command,
)
from app.ui.lms_hub import LN_PATTERN, ln_callback
from app.ui.nav import nv_callback
from app.ui.study_hub import SQ_PATTERN, sq_callback

logger = logging.getLogger(__name__)

DELETE_CALLBACK_PATTERN = r"^del:\d+$"
NAV_CALLBACK_PATTERN = r"^nv:"
MATKUL_CALLBACK_PATTERN = r"^mk:"
ROUTINE_CALLBACK_PATTERN = r"^r[td]:"
RETRY_CALLBACK_PATTERN = r"^" + RETRY_CALLBACK_PREFIX


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log the error and tell the user. PTB retries polling itself with backoff."""
    error = context.error
    if isinstance(error, Conflict):
        logger.error(
            "Telegram 409 Conflict: another instance may be polling with this bot "
            "token. Polling will retry with backoff."
        )
        return
    logger.error("Unhandled exception in handler", exc_info=error)
    if isinstance(update, Update) and update.effective_message is not None:
        try:
            await update.effective_message.reply_text(texts.INTERNAL_ERROR)
        except Exception:
            logger.exception("failed to send error reply")


# --- Lifecycle hooks -------------------------------------------------------


async def on_startup(application: Application) -> None:
    """Seed, start the routine engine and runner, then the APScheduler."""
    data = application.bot_data
    _purge_ask_data(application)
    _seed_routines(application)
    runner = data.get("routine_runner")
    if runner is not None:
        runner.start()
    engine = data.get("routine_engine")
    if engine is not None:
        try:
            await engine.start()
        except Exception as exc:  # noqa: BLE001 - the 30 s tick retries
            logger.error("routine engine start failed (%s)", type(exc).__name__)
    scheduler = build_scheduler(application, data["settings"])
    scheduler.start()
    data["scheduler"] = scheduler
    agent = data.get("agent")
    if agent is not None:
        try:
            await agent.refresh_mcp_tools()
        except Exception as exc:  # noqa: BLE001 - MCP tools are optional
            logger.error("agent mcp refresh failed (%s)", type(exc).__name__)


async def on_shutdown(application: Application) -> None:
    """Stop the scheduler and runner before resources close."""
    runner = application.bot_data.get("routine_runner")
    if runner is not None:
        try:
            await runner.stop()
        except Exception:
            logger.exception("routine runner stop failed")
    scheduler = application.bot_data.pop("scheduler", None)
    if scheduler is not None:
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            logger.exception("scheduler shutdown failed")


def _purge_ask_data(application: Application) -> None:
    store = application.bot_data.get("store")
    settings = application.bot_data.get("settings")
    if store is None or settings is None:
        return
    try:
        store.purge_ask_data(datetime.now(LOCAL_TZ), settings.followup_idle_minutes)
    except Exception as exc:  # noqa: BLE001 - housekeeping must not block startup
        logger.error("ask data purge failed (%s)", type(exc).__name__)


def _seed_routines(application: Application) -> None:
    data = application.bot_data
    repo = data.get("routine_repo")
    settings = data.get("settings")
    if repo is None or settings is None:
        return
    try:
        seed_default_routines(repo, settings, data.get("clock") or SystemClock())
    except Exception as exc:  # noqa: BLE001 - seeding must not block startup
        logger.error("routine seed failed (%s)", type(exc).__name__)


async def post_init(application: Application) -> None:
    # Order: migrated store, silent purge, seed, engine, then scheduler.
    await on_startup(application)
    try:
        await register_bot_commands(application)
    except Exception as exc:  # noqa: BLE001 - menu registration must not block startup
        logger.error("register_bot_commands failed (%s)", type(exc).__name__)
    logger.info("bot started")


async def post_shutdown(application: Application) -> None:
    try:
        await on_shutdown(application)
    finally:
        data = application.bot_data
        hindsight = data.get("hindsight")
        if hindsight is not None:
            await hindsight.aclose()
        lms_sync = data.get("lms_sync")
        if lms_sync is not None:
            try:
                await lms_sync.aclose()
            except Exception:
                logger.exception("lms close failed")
        agent = data.get("agent")
        if agent is not None:
            try:
                await agent.aclose()
            except Exception as exc:  # noqa: BLE001 - keep closing the store
                logger.error("agent close failed (%s)", type(exc).__name__)
        store = data.get("store")
        if store is not None:
            store.close()


def register_handlers(application: Application, settings: Settings, store: Store) -> None:
    """Register handlers in the order defined by design.md."""
    register_gate(application, settings.allowed_user_id)  # group -1

    add = application.add_handler
    add(CommandHandler("start", start_command))
    add(CommandHandler("menu", menu_command))
    add(CommandHandler("help", help_command))
    add(CommandHandler("last", last_handler))
    add(CommandHandler("undo", undo_handler))
    add(CallbackQueryHandler(nv_callback, pattern=NAV_CALLBACK_PATTERN))
    add(CallbackQueryHandler(ln_callback, pattern=LN_PATTERN))
    add(CallbackQueryHandler(sq_callback, pattern=SQ_PATTERN))
    add(CallbackQueryHandler(delete_callback, pattern=DELETE_CALLBACK_PATTERN))
    add(CallbackQueryHandler(delete_flow_callback, pattern=DELETE_FLOW_PATTERN))
    add(CallbackQueryHandler(last_callback, pattern=LAST_PATTERN))
    add(CommandHandler("ask", ask_command))
    add(CommandHandler("refresher", refresher_command))
    add(CommandHandler("quiz", quiz_command))
    add(CommandHandler("jawab", jawab_command))
    add(CommandHandler("matkul", matkul_command))
    add(CommandHandler("selesai", selesai_command))
    add(CommandHandler("routine", routine_command))
    add(CommandHandler("catat", catat_command))
    add(CommandHandler("jadwal", jadwal_command))
    add(CommandHandler("tugas", tugas_command))
    add(CommandHandler("materi", materi_command))
    add(CommandHandler("lms", lms_command))
    add(CommandHandler("status", status_command))
    add(CommandHandler("model", model_command))
    add(CallbackQueryHandler(matkul_callback, pattern=MATKUL_CALLBACK_PATTERN))
    add(CallbackQueryHandler(routine_callback, pattern=ROUTINE_CALLBACK_PATTERN))
    add(CallbackQueryHandler(session_callback, pattern=AQ_PATTERN))
    add(CallbackQueryHandler(retry_callback, pattern=RETRY_CALLBACK_PATTERN))
    # Agent: /baru is not in the Telegram menu. Both are inert without bot_data["agent"].
    add(CommandHandler("baru", new_chat_command))
    add(CallbackQueryHandler(agent_callback, pattern=AG_PATTERN))
    # One handler for every non-command message.
    add(
        MessageHandler(
            filters.UpdateType.MESSAGE & ~filters.COMMAND & ~filters.StatusUpdate.ALL,
            dispatch,
            block=False,
        )
    )
    add(MessageHandler(filters.COMMAND, unknown_command))
    application.add_error_handler(error_handler)


def _setup_lms(application: Application, settings: Settings, clock: SystemClock) -> None:
    """Wire LMS sync. A missing token disables LMS; the rest of the bot is unaffected."""
    lms = settings.lms
    if not lms.enabled:
        logger.info("LMS disabled: LMS_WS_TOKEN is not set")
        return
    bot = application.bot

    async def send(text: str, markup: object = None, *, parse_mode: str | None = None) -> object:
        extra: dict[str, object] = {}
        if markup is not None:
            extra["reply_markup"] = markup
        if parse_mode is not None:
            extra["parse_mode"] = parse_mode
        return await bot.send_message(chat_id=settings.allowed_user_id, text=text, **extra)

    sync = LmsSync(
        lms,
        LmsStore(lms.db_path),
        MoodleClient(lms),
        MergeScheduleSource(PayloadScheduleSource(), FileScheduleSource(lms.schedule_file)),
        send,
        clock,
    )
    if lms.docs_enabled:
        sync.listeners.append(LmsDocsWriter(sync.store, lms.docs_dir))
    application.bot_data["lms_sync"] = sync
    runner = application.bot_data.get("routine_runner")
    if runner is not None:
        runner.lms_sync = sync


def _setup_agent(application: Application, settings: Settings, hindsight: Any) -> None:
    """Build the agent when a provider is configured; otherwise leave bot_data alone."""
    bot_data = application.bot_data
    bundle = build_agent(settings, bot_data, hindsight)
    if bundle is None:
        logger.info("Agent disabled: no provider key and model")
        return
    bot_data["agent"] = bundle
    sync = bot_data.get("lms_sync")
    if sync is not None:
        sync.folder_ensurer = DriveFolderEnsurer(
            lambda: bundle.mcp_client, enabled=settings.course_folders_ensure_enabled
        )
    runner = bot_data.get("routine_runner")
    if runner is not None:
        runner.agent_runner = bundle.runner
        runner.bot_data = bot_data


def _setup_media(
    bot_data: dict, settings: Settings, router: Any, transcriber: Any = None
) -> None:
    """Media worker for photos and scans, only when a provider is usable."""
    worker = build_worker(settings, router, transcriber=transcriber)
    if worker is None or not worker.configured:
        logger.info("Media worker disabled: off or no provider key")
        return
    bot_data["media"] = worker


def build_application(settings: Settings) -> Application:
    """Create the store, clients and the PTB application with all handlers."""
    store = Store(settings.state_db_path)
    router = OpenRouterRouter(settings)
    hindsight = HindsightReader.from_settings(settings)
    clock = SystemClock()

    application = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    bot_data: dict[Any, Any] = application.bot_data
    bot_data["settings"] = settings
    bot_data["store"] = store
    bot_data["router"] = router
    bot_data["hindsight"] = hindsight
    bot_data[BOT_DATA_CHAT_ID] = settings.allowed_user_id
    bot_data["clock"] = clock

    bot = application.bot
    transcriber = OpenRouterTranscriber(router, settings.capture_audio_models)
    vision = OpenRouterVisionReader(router, settings.capture_vision_models)
    link_reader = LinkReader(SystemResolver(), max_bytes=settings.capture_link_max_bytes)
    bot_data["capture_service"] = CaptureService(
        store,
        settings.notes_dir,
        settings,
        transcriber,
        vision,
        link_reader,
        router,
        clock,
        downloader=telegram_downloader(bot),
    )
    bot_data["capture_queue"] = CaptureQueue(settings.capture_concurrency)

    repo = RoutineRepo(store)
    runner = RoutineRunner(
        repo, store, hindsight, router, settings, bot, settings.allowed_user_id, clock
    )
    engine = RoutineEngine(
        repo,
        store,
        runner,
        bot,
        settings.allowed_user_id,
        clock,
        settings.followup_idle_minutes,
    )
    bot_data["routine_repo"] = repo
    bot_data["routine_runner"] = runner
    bot_data["routine_engine"] = engine

    prompts.bind_store(store)
    _setup_lms(application, settings, clock)
    _setup_agent(application, settings, hindsight)
    _setup_media(bot_data, settings, router, transcriber)
    register_handlers(application, settings, store)
    return application


def main() -> None:
    settings = load_settings()  # exits non-zero on invalid config
    setup_logging(settings)
    try:
        application = build_application(settings)
        application.run_polling(
            drop_pending_updates=False,
            allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY],
        )
    except Exception as exc:
        # Logged through the redacting handler, so the token never reaches
        # stderr via a raw traceback. SystemExit carries only a short message.
        if isinstance(exc, InvalidToken):
            logger.critical("Telegram rejected the bot token; check TELEGRAM_BOT_TOKEN.", exc_info=True)
            raise SystemExit("startup failed: invalid Telegram bot token") from None
        logger.critical("startup failed: %s", type(exc).__name__, exc_info=True)
        raise SystemExit("startup failed; see logs") from None


if __name__ == "__main__":
    main()
