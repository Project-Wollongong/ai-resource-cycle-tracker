from datetime import date, datetime

from app.models import Announcement, EvidenceDocument, P3Event, P3ParseRun, Stock
from app.services.p5_catalyst_agent import load_events

AS_OF = date(2026, 7, 3)


def _event(db, stock, name, released, *, validity="current", validity_updated_at=None, active=True):
    ann = Announcement(stock_id=stock.id, ann_id=name, headline=name, ann_date=released)
    db.add(ann)
    db.flush()
    doc = EvidenceDocument(stock_id=stock.id, announcement_id=ann.id, source_type="asx_pdf", source_id=name)
    db.add(doc)
    db.flush()
    run = P3ParseRun(evidence_document_id=doc.id, parser_name="t", parser_version="t", input_hash=name, status="parsed")
    db.add(run)
    db.flush()
    event = P3Event(announcement_id=ann.id, evidence_document_id=doc.id, parse_run_id=run.id, stock_id=stock.id,
                    event_type="Drilling Completed", event_title=name, primary_family="F01",
                    event_status="completed", occurred_on=released.date(), validity_status=validity,
                    validity_updated_at=validity_updated_at, active_result=active)
    db.add(event)
    db.flush()
    return event


def _stock(db):
    stock = Stock(code="CAT", name="Catalyst", commodity="gold")
    db.add(stock)
    db.flush()
    return stock


def test_replay_does_not_see_events_released_after_the_sydney_day(db_session):
    stock = _stock(db_session)
    before = _event(db_session, stock, "before", datetime(2026, 7, 2, 23, 0))
    _event(db_session, stock, "next-sydney-morning", datetime(2026, 7, 3, 21, 0))  # 4 July 07:00 AEST

    assert [e.event_id for e in load_events(db_session, stock.id, AS_OF)] == [before.id]


def test_superseded_events_drop_only_from_when_they_were_superseded(db_session):
    stock = _stock(db_session)
    later = _event(db_session, stock, "superseded-later", datetime(2026, 7, 1, 1, 0),
                   validity="superseded", validity_updated_at=datetime(2026, 8, 1))
    _event(db_session, stock, "superseded-before", datetime(2026, 6, 1, 1, 0),
           validity="superseded", validity_updated_at=datetime(2026, 6, 15))
    _event(db_session, stock, "withdrawn-unknown-time", datetime(2026, 6, 1, 2, 0), validity="withdrawn")
    _event(db_session, stock, "inactive", datetime(2026, 6, 1, 3, 0), active=False)

    assert [e.event_id for e in load_events(db_session, stock.id, AS_OF)] == [later.id]
    # Today's view drops every event that is no longer current.
    assert load_events(db_session, stock.id) == []
