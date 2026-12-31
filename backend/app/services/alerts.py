"""Telegram alerts when the daily pipeline fails or ASX blocks us.

The daily report only goes out after a clean run, so a broken run used to be
silent. This module looks at the stats a run returns and sends one short
message when something needs a human:

- the run crashed (an error starting with "fatal:"), or raised outright;
- ASX refused announcement requests (401/403/429, non-JSON, unreachable),
  which usually means the public token rotated or bot protection kicked in;
- price downloads that failed, and other per-stock errors.

The same alert is not repeated within ALERT_REPEAT_HOURS, so a stuck source
doesn't page every run. Sending never raises.
"""

import html
import logging
import threading
import time

from ..config import settings
from ..notify.telegram import TelegramNotifier

logger = logging.getLogger(__name__)

MAX_LISTED = 8
_last_sent: dict[str, float] = {}
_lock = threading.Lock()


def _listed(items: list) -> str:
    shown = ", ".join(html.escape(str(x)) for x in items[:MAX_LISTED])
    more = len(items) - MAX_LISTED
    return f"{shown} 等 {len(items)} 项" if more > 0 else shown


def problems_in(stats: dict) -> list[tuple[str, str]]:
    """Return (key, line) pairs; the key is used to suppress repeats."""
    if stats.get("skipped"):
        return []
    found: list[tuple[str, str]] = []
    errors = [str(e) for e in stats.get("errors") or []]
    fatal = [e for e in errors if e.startswith("fatal:")]
    if fatal:
        found.append(("fatal", f"❌ 每日流程中途崩溃：{html.escape(fatal[0][6:][:300])}"))
    blocked = stats.get("blocked_sources") or []
    if blocked:
        found.append((
            "asx_blocked",
            f"🚫 ASX 公告接口拒绝请求（{_listed(blocked)}）。"
            "常见原因是网站的公开 token 换了，或触发了反爬，请检查 ASX_ACCESS_TOKEN。",
        ))
    price_failures = stats.get("price_failures") or {}
    if price_failures:
        found.append(("prices", f"📉 {len(price_failures)} 只股票没取到行情：{_listed(sorted(price_failures))}"))
    other = [e for e in errors if not e.startswith("fatal:")]
    if other:
        found.append(("errors", f"⚠️ {len(other)} 处出错：{_listed(other)}"))
    return found


def _should_send(key: str, now: float) -> bool:
    window = settings.alert_repeat_hours * 3600
    with _lock:
        last = _last_sent.get(key)
        if last is not None and now - last < window:
            return False
        _last_sent[key] = now
        return True


def send_alert(lines: list[str], notifier: TelegramNotifier | None = None) -> bool:
    text = "<b>AI Resource Cycle Tracker 告警</b>\n" + "\n".join(lines)
    try:
        result = (notifier or TelegramNotifier()).send(text)
    except Exception:  # noqa: BLE001 — alerting must never break the caller
        logger.exception("alert delivery raised")
        return False
    if result.skipped:
        logger.warning("alert not sent, Telegram not configured: %s", lines)
    return result.sent


def alert_on_pipeline(stats: dict, trigger: str, notifier: TelegramNotifier | None = None) -> bool:
    if not settings.enable_failure_alerts:
        return False
    now = time.time()
    fresh = [line for key, line in problems_in(stats) if _should_send(key, now)]
    if not fresh:
        return False
    run = stats.get("duration_s")
    header = f"触发方式：{html.escape(trigger)}" + (f"，耗时 {run} 秒" if run is not None else "")
    return send_alert([header, *fresh], notifier)


def alert_on_crash(exc: BaseException, trigger: str, notifier: TelegramNotifier | None = None) -> bool:
    if not settings.enable_failure_alerts or not _should_send("crash", time.time()):
        return False
    detail = html.escape(f"{type(exc).__name__}: {exc}"[:300])
    return send_alert([f"触发方式：{html.escape(trigger)}", f"❌ 每日流程没能运行：{detail}"], notifier)
