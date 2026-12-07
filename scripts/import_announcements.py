"""Import locally downloaded historical ASX PDFs and recompute their features."""

import argparse
import json
import logging
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.database import SessionLocal, init_db  # noqa: E402
from app.analysis.ai_stub import (  # noqa: E402
    AnnouncementDocument,
    get_analyzer,
    insight_metrics_with_document,
)
from app.analysis.classifier import classify  # noqa: E402
from app.analysis.p3_family_classifier import classify_families  # noqa: E402
from app.config import settings  # noqa: E402
from app.models import Announcement, Stock  # noqa: E402
from app.services.qualitative_mining_context import enrich_qualitative_context  # noqa: E402
from app.services.historical_evidence_import import import_historical_evidence, validate_historical_pdf  # noqa: E402
from app.services.evidence_text_extractor import extract_pdf_text  # noqa: E402
from app.services.p3_parse_service import parse_evidence  # noqa: E402
from app.services.p4_feature_service import compute_all_features  # noqa: E402


logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)
FILENAME = re.compile(r"^(?P<code>[A-Za-z0-9]{1,10})_(?P<date>\d{4}-\d{2}-\d{2})_(?P<kind>[^_]+(?:_[^_]+)*)\.pdf$", re.IGNORECASE)


def parse_filename(path: Path) -> tuple[str, datetime, str]:
    match = FILENAME.match(path.name)
    if match is None:
        raise ValueError("expected CODE_YYYY-MM-DD_TYPE.pdf")
    try:
        source_date = datetime.strptime(match.group("date"), "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("filename date is not a real calendar date") from exc
    return match.group("code").upper(), source_date, match.group("kind")


def _result(path: Path, status: str, reason: str = "", **extra) -> dict:
    return {"file": path.name, "status": status, "reason": reason, **extra}


# P03 routes a document by its headline: an Appendix 5B is only scanned past the
# summary section when the classifier recognises the standard form, and it
# recognises it from the wording ASX itself uses. A descriptive title such as
# "Historical 5B report 2024-12-31" classifies as nothing, so section 8 — the
# funding-runway block, which sits on page 30-odd of a combined filing — is
# never reached and the import silently yields no financial facts.
_ASX_TITLES = {
    "5B": "Quarterly Activities/Appendix 5B Cash Flow Report",
    "4C": "Quarterly Cash Flow Report Appendix 4C",
}


# Letterhead. An ASX announcement opens with the company's address block, so
# the headline is never the first line and these are what stands between.
_LETTERHEAD = re.compile(
    r"^(asx[\s:]|level \d|suite |po box |www\.|.+@.+\..+|\+?\d[\d\s()+-]{7,}$|"
    r"\d{1,2}\s+\w+\s+20\d{2}$|abn\b|acn\b)",
    re.IGNORECASE,
)
# Australian address lines end in a state and a four-digit postcode, which is
# what "Haymarket NSW 2000" is and what a headline never is.
_ADDRESS_TAIL = re.compile(r"\b(NSW|VIC|QLD|WA|SA|TAS|NT|ACT)\s+\d{4}\s*$", re.IGNORECASE)


def _headline_from_pdf(path: Path) -> str | None:
    """The announcement's own headline, read off its first page.

    Inventing a title would be the easy path and the wrong one. P03 routes a
    document by its headline, so a fabricated one decides the classification
    by fiat: whatever we wrote is what the document becomes. The real headline
    lets the classifier succeed or fail on its merits, and a failure is then a
    finding about the classifier rather than something papered over at import.
    """
    try:
        text, _ = extract_pdf_text(path)
    except Exception:
        return None
    for line in (item.strip() for item in text.split("\n")):
        if len(line) < 18 or len(line) > 160:
            continue
        if _LETTERHEAD.match(line) or _ADDRESS_TAIL.search(line):
            continue
        # a headline is a sentence, not a label, a fragment or a phone number
        if len(line.split()) < 4:
            continue
        letters = sum(character.isalpha() for character in line)
        if letters < len(line) * 0.6:
            continue
        if line.isupper():  # "ASX ANNOUNCEMENT" and friends
            continue
        return line
    return None


def _document_title(kind: str, source_date, path: Path | None = None) -> str:
    """The headline to store, preferring the document's own.

    Quarterlies keep the generated ASX wording: their cover pages vary too
    much to read reliably, and section 8 is only scanned when the classifier
    recognises the standard form by name.
    """
    quarter = source_date.date() if hasattr(source_date, "date") else source_date
    base = _ASX_TITLES.get(kind.upper())
    if base is not None:
        return f"{base} - {quarter}"
    headline = _headline_from_pdf(path) if path is not None else None
    return headline or f"Historical {kind} report {quarter}"


def _attach_announcement(session, stock, evidence, kind, source_date, path) -> None:
    """Give a historical document the announcement row live ingest would give it.

    The importer stored evidence and parsed it, and stopped there. That is
    enough for a quarterly, whose value is the section 8 facts P03 reads. It
    is not enough for a drill result: the intercepts, and the percentile that
    says whether 3.9% TREO is good *for this company*, are produced by the
    announcement analyzer, and the analyzer runs against announcement rows.
    Imported drill results therefore arrived with no metrics at all, which is
    the one thing they were imported for.

    Quarterlies keep their existing path; they already work and already have
    their own route into the funding features.
    """
    if kind.upper() in _ASX_TITLES:
        return

    headline = evidence.title
    classification = classify(headline)
    families = classify_families(headline, {})
    announcement = Announcement(
        stock_id=stock.id,
        ann_id=f"historical:{evidence.file_hash_sha256[:52]}",
        headline=headline,
        ann_date=source_date,
        url="",
        price_sensitive=False,
        ann_type=classification.ann_type,
        type_score=classification.type_score,
        matched_keywords=json.dumps(classification.matched_keywords),
        raw_payload="{}",
        document_category=families.document_category,
        official_header_type=families.official_header_type,
        official_subtype=families.official_subtype,
        standard_form=families.standard_form,
        event_families_json=json.dumps(families.families, ensure_ascii=False),
        event_labels_json=json.dumps(families.event_labels, ensure_ascii=False),
        revision_tags_json=json.dumps(families.revision_tags, ensure_ascii=False),
        classification_source=families.source,
    )

    analyzer = get_analyzer(settings.ai_analyzer)
    text, _ = extract_pdf_text(path)
    insight = analyzer.analyze(headline, classification.ann_type, body_text=text, source_url="")
    if insight is not None:
        document = AnnouncementDocument(url="", text="", content_type="application/pdf",
                                        status="stored")
        metrics = insight_metrics_with_document(insight, document)
        metrics = enrich_qualitative_context(
            session, stock.code, metrics,
            ann_type=classification.ann_type, price_sensitive=False,
        )
        announcement.ai_summary = insight.summary
        announcement.ai_metrics = json.dumps(metrics, ensure_ascii=False)

    session.add(announcement)
    session.flush()
    evidence.announcement_id = announcement.id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, default=ROOT / "data" / "inbox")
    parser.add_argument("--dry-run", action="store_true", help="report planned imports without writing data")
    parser.add_argument("--stock", help="only import one ASX code")
    parser.add_argument("--attach-announcements", action="store_true",
                        help="create announcement rows for new non-quarterly PDFs; filename dates must be verified publication dates")
    args = parser.parse_args()
    inbox = args.inbox.expanduser().resolve()
    target = args.stock.upper() if args.stock else None
    files = sorted(inbox.glob("*.pdf")) if inbox.is_dir() else []
    results: list[dict] = []
    touched_stock_ids: set[int] = set()

    if not inbox.is_dir():
        print(json.dumps({"error": f"inbox does not exist: {inbox}"}, ensure_ascii=False))
        raise SystemExit(2)
    if not args.dry_run:
        init_db()

    with SessionLocal() as session:
        stocks = {stock.code: stock for stock in session.query(Stock).all()}
        for path in files:
            try:
                code, source_date, kind = parse_filename(path)
                if target and code != target:
                    results.append(_result(path, "skipped", "filtered by --stock")); continue
                stock = stocks.get(code)
                if stock is None:
                    results.append(_result(path, "skipped", f"stock code {code} is not in the watchlist")); continue
                if args.dry_run:
                    results.append(_result(path, "planned", f"{code} {source_date.date()} {kind}")); continue
                validate_historical_pdf(path)
                # Validate before creating any evidence row or storage directory:
                # damaged and image-only PDFs are skipped without side effects.
                extract_pdf_text(path)
                evidence, created = import_historical_evidence(
                    session, stock=stock, local_pdf_path=path,
                    title=_document_title(kind, source_date, path), source_date=source_date,
                )
                if not created:
                    results.append(_result(path, "skipped", "duplicate file hash", evidence_id=evidence.id)); continue
                if args.attach_announcements:
                    _attach_announcement(session, stock, evidence, kind, source_date, path)
                run = parse_evidence(session, evidence)
                session.commit()
                touched_stock_ids.add(stock.id)
                results.append(_result(path, "success", parse_status=run.status, evidence_id=evidence.id))
            except Exception as exc:
                session.rollback()
                results.append(_result(path, "skipped", str(exc)))

        features = compute_all_features(session, sorted(touched_stock_ids)) if touched_stock_ids and not args.dry_run else None
    print(json.dumps({"inbox": str(inbox), "dry_run": args.dry_run, "results": results, "features": features}, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
