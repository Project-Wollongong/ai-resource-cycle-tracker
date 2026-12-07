from app.models import FusionRecord, PipelineRun, PipelineRunItem, PriceBar, Stock
from app.services.p56_local_run import _engine_status, run_active_watchlist
from conftest import make_bars


def test_offline_run_records_active_stocks_and_reuses_fusion(db_session):
    priced = Stock(code="PRC", name="Priced", commodity="gold", active=True)
    db_session.add_all([
        priced,
        Stock(code="NOP", name="No prices", commodity="gold", active=True),
        Stock(code="OFF", name="Inactive", commodity="gold", active=False),
    ])
    db_session.flush()
    bars = make_bars([1.0] * 70)
    db_session.add_all([
        PriceBar(stock_id=priced.id, date=bar.date, open=bar.open, high=bar.high,
                 low=bar.low, close=bar.close, volume=bar.volume)
        for bar in bars
    ])
    db_session.commit()

    first = run_active_watchlist(db_session)
    second = run_active_watchlist(db_session)

    assert sorted(first["per_stock"]) == ["NOP", "PRC"]
    assert first["per_stock"]["NOP"]["outcome"] == "insufficient_data"
    assert first["per_stock"]["PRC"]["data_date"] == bars[-1].date.isoformat()
    assert first["per_stock"]["PRC"] == second["per_stock"]["PRC"]
    assert db_session.query(FusionRecord).count() == 1
    assert db_session.query(PipelineRunItem).filter_by(run_id=second["run_id"]).count() == 2
    assert db_session.get(PipelineRun, second["run_id"]).status == "partial"


def test_no_material_change_is_distinct_from_insufficient_data():
    assert _engine_status([{"status": "no_material_change"}]) == "no_material_change"
    assert _engine_status([{"status": "insufficient_data"}]) == "insufficient_data"
