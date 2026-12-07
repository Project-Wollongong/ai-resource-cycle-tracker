import json
from datetime import date

from app.models import AnalyticalSignal, Announcement, FusionRecord, P4Feature, PriceBar, Stock
from app.services.p56_historical_replay import _forward_outcomes, replay
from conftest import make_bars
from test_p5_fundamental_agent import _fact, _source


def test_replay_excludes_later_and_unverified_documents_without_writes(db_session):
    s = db_session
    stock = Stock(code="HIS", name="Replay", commodity="gold")
    s.add(stock)
    s.flush()
    release = date(2026, 10, 30)
    visible_source = _source(s, stock, "quarterly", date(2026, 9, 30))
    visible_source[0].file_hash_sha256 = "a" * 64
    visible_source[0].historical_baseline = True
    unverified = _source(s, stock, "historical:HIS:undated", date(2026, 10, 1))
    future = _source(s, stock, "future", date(2026, 11, 2))
    s.get(Announcement, unverified[0].announcement_id).url = "https://example.test/unverified.pdf"
    s.get(Announcement, future[0].announcement_id).url = "https://example.test/future.pdf"
    quarter = date(2026, 9, 30)
    for source, value in ((visible_source, 1.4), (unverified, 9), (future, 20)):
        cash = _fact(s, stock, source, quarter, value * 100)
        burn = _fact(s, stock, source, quarter, -100, kind="total_relevant_outgoings")
        s.add(P4Feature(
            stock_id=stock.id, as_of_date=quarter, evidence_document_id=source[0].id,
            feature_group="funding", feature_name="cash_runway_quarters",
            value_json=json.dumps({"numeric": value}), input_refs_json=json.dumps([cash.id, burn.id]),
        ))
    for bar in make_bars([1.0] * 105, start=date(2026, 7, 1)):
        s.add(PriceBar(stock_id=stock.id, date=bar.date, open=bar.open, high=bar.high,
                       low=bar.low, close=bar.close, volume=bar.volume))
    s.commit()
    result = replay(s, {
        "documents": [{"sha256": "a" * 64, "published": release.isoformat(),
                       "source_url": "https://example.test/publisher.pdf"}],
        "checkpoints": {"HIS": ["2026-10-29", release.isoformat()]},
    })
    pre, post = result["points"]
    assert pre["fundamental"][0]["status"] == "insufficient_data"
    assert post["fundamental"][0]["evidence_ids"] == [visible_source[0].id]
    assert "1.40" in post["fundamental"][0]["summary"]
    assert post["last_bar"] <= post["as_of"] < post["forward"]["5"]["entry_date"]
    assert result["coverage"]["HIS"] == {"dated_documents": 2, "excluded_undated": 1}
    assert s.query(AnalyticalSignal).count() == s.query(FusionRecord).count() == 0


def test_forward_outcomes_do_not_substitute_missing_benchmark_dates():
    bars = make_bars([100, 100, 101, 102, 103, 104, 105])
    result = _forward_outcomes(bars, bars[0].date, {bars[0].date: 100, bars[-1].date: 102})
    assert result["5"]["return_pct"] == 5.0
    assert result["5"]["excess_pct"] is None
    assert result["20"]["status"] == "insufficient_forward_bars"
