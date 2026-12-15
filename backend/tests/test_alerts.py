import pytest

from app.config import settings
from app.notify.base import PushResult
from app.services import alerts


class FakeNotifier:
    def __init__(self, result=PushResult(sent=True)):
        self.sent: list[str] = []
        self.result = result

    def send(self, text: str) -> PushResult:
        self.sent.append(text)
        return self.result


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    alerts._last_sent.clear()
    monkeypatch.setattr(settings, "enable_failure_alerts", True)
    monkeypatch.setattr(settings, "alert_repeat_hours", 6)
    yield
    alerts._last_sent.clear()


def test_clean_run_sends_nothing():
    notifier = FakeNotifier()
    assert alerts.alert_on_pipeline({"errors": [], "blocked_sources": []}, "scheduled", notifier) is False
    assert notifier.sent == []


def test_skipped_run_sends_nothing():
    notifier = FakeNotifier()
    assert alerts.alert_on_pipeline({"skipped": True}, "scheduled", notifier) is False


def test_asx_block_names_the_token():
    notifier = FakeNotifier()
    assert alerts.alert_on_pipeline({"errors": [], "blocked_sources": ["AGY", "HAS"]}, "scheduled", notifier)
    assert "ASX_ACCESS_TOKEN" in notifier.sent[0]
    assert "AGY, HAS" in notifier.sent[0]


def test_fatal_error_and_html_is_escaped():
    notifier = FakeNotifier()
    alerts.alert_on_pipeline({"errors": ["fatal:<boom>"], "blocked_sources": []}, "cli", notifier)
    assert "&lt;boom&gt;" in notifier.sent[0]


def test_long_error_lists_are_truncated():
    errors = [f"score:S{i}:x" for i in range(20)]
    notifier = FakeNotifier()
    alerts.alert_on_pipeline({"errors": errors}, "scheduled", notifier)
    assert "等 20 项" in notifier.sent[0]


def test_same_alert_is_not_repeated_within_window():
    notifier = FakeNotifier()
    stats = {"errors": [], "blocked_sources": ["AGY"]}
    assert alerts.alert_on_pipeline(stats, "scheduled", notifier)
    assert not alerts.alert_on_pipeline(stats, "scheduled", notifier)
    assert len(notifier.sent) == 1


def test_disabled_alerts_send_nothing(monkeypatch):
    monkeypatch.setattr(settings, "enable_failure_alerts", False)
    notifier = FakeNotifier()
    assert not alerts.alert_on_pipeline({"errors": ["fatal:x"]}, "scheduled", notifier)


def test_crash_alert_and_notifier_errors_do_not_raise():
    class Broken:
        def send(self, text):
            raise RuntimeError("network down")

    assert alerts.alert_on_crash(ValueError("db locked"), "scheduled", Broken()) is False


def test_price_download_failures_are_reported():
    notifier = FakeNotifier()
    alerts.alert_on_pipeline({"errors": [], "price_failures": {"HAS": "HTTPError"}}, "scheduled", notifier)
    assert "HAS" in notifier.sent[0]
