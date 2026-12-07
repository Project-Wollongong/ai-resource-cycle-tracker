"""Narrow, read-only placement-chain pilot over verified local ASX documents."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import re

from pypdf import PdfReader
from sqlalchemy.orm import Session

from ..models import Announcement, EvidenceDocument, Stock
from .evidence_storage import sha256_file


@dataclass(frozen=True)
class Disclosure:
    code: str
    published: date
    document_id: int | str
    category: str
    headline: str
    page_one: str
    support_text: str = ""


@dataclass
class Tranche:
    label: str
    shares: int
    conditional: bool
    rule_7_1: bool
    issued_document_id: int | str | None = None
    approval_document_id: int | str | None = None
    issue_reference_id: int | str | None = None
    cash_document_id: int | str | None = None
    net_proceeds_aud: Decimal | None = None
    share_rounding: int = 0
    approval_resolution: str | None = None
    approval_notice_id: int | str | None = None
    approval_resolution_numbers: tuple[int, ...] = ()
    approved_shares: int | None = None
    cancelled_document_id: int | str | None = None


@dataclass
class Placement:
    source: Disclosure
    status: str
    price_aud: Decimal | None
    tranches: list[Tranche] = field(default_factory=list)
    financing_date: date | None = None
    gross_offer_aud: Decimal | None = None


_COUNT = r"\d{1,3}(?:,\d{3})+|\d{4,}"
_TRANCHE = re.compile(
    rf"\(\s*(?P<shares>{_COUNT})\s+shares\b(?P<terms>[^)]*)\)\s*[^.;]{{0,230}}?"
    r"\(\s*[\"\u201c\u201d]?\s*(?P<label>tranche\s+(?:one|two|three|[1-3]))\s*[\"\u201c\u201d]?\s*\)",
    re.IGNORECASE,
)
_ISSUED = re.compile(rf"\bissue today of\s+(?P<shares>{_COUNT})\s+fully paid ordinary shares\b", re.I)
_PRICE = re.compile(r"\bthe placement was at\s+A?\$(?P<price>\d+(?:\.\d+)?)\s+per share\b", re.I)
_COMMITMENTS = re.compile(r"\breceived firm commitments for\b[^.]{0,180}\bplacement\b", re.I)
_RULE_7_1 = re.compile(r"\blisting rules? 7\.1\b(?!\.\d)", re.I)
_APPROVAL = re.compile(r"^\s*(?P<resolution>\d+)\.?\s+APPROVAL TO ISSUE (?P<label>TRANCHE [1-3]) PLACEMENT SHARES\s+.*\s+Carried\s*$", re.I)
_LATE_ISSUE = re.compile(r"^completion of (?P<label>tranche [1-3]) placement\b", re.I)
_RECEIPT = re.compile(
    r"\b(?P<label>tranche (?:one|two|three|[1-3])) completed on\b[^.]{0,100}?,\s*"
    r"with net proceeds of A?\$(?P<amount>\d+(?:\.\d+)?)\s*(?:million|M)\s+received during the quarter\b", re.I,
)
_QUOTED = re.compile(rf"\b(?P<code>[A-Z0-9]+) ORDINARY FULLY PAID (?P<shares>{_COUNT}) (?P<date>\d{{2}}/\d{{2}}/\d{{4}})\b")
_PRIOR_FILING = re.compile(
    r"\b(?P<date>\d{2}-[A-Za-z]{3}-\d{4}) \d{2}:\d{2} "
    r"(?:Announcement Title )?New\s*-\s*Proposed issue of securities\s*-\s*"
    r"(?:[A-Z0-9]+ Selected Appendix 3B to submit quotation request )?A placement or other type of issue", re.I,
)
_QUOTATION_TRANCHE = re.compile(r"\bissue of (?P<label>tranche [1-3]) placement shares following shareholder approval\b", re.I)
_LABELS = {"1": "one", "2": "two", "3": "three"}
_DAY = r"\d{1,2} [A-Za-z]+ \d{4}"
_DECIMAL = r"\d+(?:\.\d+)?"
_SINGLE_LOT = re.compile(rf"\btotal placement:\s*A?\${_DECIMAL}\s+million\s*\((?P<shares>{_COUNT}) shares\)", re.I)
_BULLET_LOT = re.compile(
    rf"\b(?P<label>tranche [1-3])\s*[-\u2013\u2014]\s*approximately\s+(?P<number>{_DECIMAL})"
    r"\s+million new shares(?P<terms>[^;.]*(?:\.(?=\d)[^;.]*)*)", re.I,
)
_OFFER_TERMS_PRICE = re.compile(
    rf"\b(?:placement price of|issue price:?|at an issue price of)\s*A?\$(?P<price>{_DECIMAL}) per (?:new )?share\b",
    re.I,
)
_OFFER_TERMS_GROSS = re.compile(rf"\breceived firm commitments for A?\$(?P<amount>{_DECIMAL}) million\b", re.I)
_OFFER_REFERENCE = re.compile(
    rf"\bequity raise presentation released to the ASX on (?P<date>{_DAY})\b", re.I,
)
_DATED_ISSUE = re.compile(
    rf"\b(?:on (?P<issue_date>{_DAY}), [^.]{{1,170}}? issued|has today issued) "
    rf"(?P<shares>{_COUNT}) (?:new )?fully paid ordinary shares\b", re.I,
)
_ISSUE_TERMS = re.compile(
    rf"\bat a price of A?\$(?P<price>{_DECIMAL}) per (?:new )?share\b.{{0,100}}?"
    rf"\bpursuant to a (?:(?:A?\$(?P<gross>{_DECIMAL}) million) institutional )?"
    rf"placement (?:previously )?announced on (?P<date>{_DAY})\b", re.I,
)
_REFERENCED_RECEIPT = re.compile(
    rf"\bnet proceeds of A?\$(?P<amount>{_DECIMAL}) million from (?P<label>tranche [1-3])"
    r" were received during the quarter\b", re.I,
)
_RECEIPT_REFERENCE = re.compile(
    rf'\bASX announcement\s+["\u201c](?P<title>[^"\u201d]+)["\u201d]\s+dated (?P<date>{_DAY})\b', re.I,
)
_CANCELLATION = re.compile(
    rf"\bresolved not to proceed with the issue of (?:up to )?(?P<shares>{_COUNT}) "
    r"(?P<label>tranche [1-3]) placement shares previously proposed under resolution (?P<resolution>\d+)\b", re.I,
)
_GROUPED_NOTICE = re.compile(
    rf"\bas announced on (?P<placement>{_DAY}),[^.]{{0,400}}?two-tranche placement\b", re.I,
)
_GROUPED_SCOPE = re.compile(
    rf"\bas part of the second tranche of the placement, a total of (?P<shares>{_COUNT}) new shares "
    r"will be issued subject to shareholder approval as follows:.{0,900}?"
    r"under resolution (?P<first>\d+); and .{0,650}?under resolutions (?P<start>\d+) to (?P<end>\d+)\b",
    re.I,
)
_EGM_RESULT = re.compile(rf"\bresults of (?P<date>{_DAY}) extraordinary general meeting\b", re.I)
_EGM_NOTICE_DATE = re.compile(rf"\bon (?:\w+ )?(?P<date>{_DAY}) at\b", re.I)
_POLL_ROWS = re.compile(r"\b(?P<number>\d+) (?P<action>issue of|ratification of issue of) .{1,180}? ordinary \d", re.I)


def _label(value: str) -> str:
    number = value.casefold().split()[-1]
    return "tranche " + _LABELS.get(number, number)


def _shares(value: str) -> int:
    return int(value.replace(",", ""))


def _printed_date(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%d %B %Y").date()
    except ValueError:
        return None


def _grouped_approval(doc: Disclosure, notices: list[Disclosure], candidates: list[Placement]) -> bool:
    cover = " ".join(doc.page_one.split())
    result = _EGM_RESULT.search(cover)
    if not result or _printed_date(result["date"]) != doc.published:
        return False
    if not re.search(r"\ball resolutions were carried and decided by way of a poll\b", cover, re.I):
        return False
    poll = " ".join(doc.support_text.split())
    if re.search(r"\d\s+not carried\b", poll, re.I):
        return False
    # The rotated appendix is not used to infer voting outcomes. The signed cover
    # declares that every resolution passed; the appendix checks scope.
    rows = {int(m["number"]): m["action"].casefold() for m in _POLL_ROWS.finditer(poll)}
    matches = []
    for notice in notices:
        if notice.code != doc.code or notice.published >= doc.published:
            continue
        meeting = _EGM_NOTICE_DATE.search(" ".join(notice.page_one.split()))
        if not meeting or _printed_date(meeting["date"]) != doc.published:
            continue
        support = " ".join(notice.support_text.split())
        reference = _GROUPED_NOTICE.search(support)
        scope = _GROUPED_SCOPE.search(support)
        if not reference or not scope:
            continue
        first, start, end = (int(scope[key]) for key in ("first", "start", "end"))
        if not 1 <= first < start <= end <= 30:
            continue
        numbers = (first, *range(start, end + 1))
        if any(rows.get(n) != "issue of" for n in numbers):
            continue
        shares = _shares(scope["shares"])
        for placement in candidates:
            if placement.source.published != _printed_date(reference["placement"]):
                continue
            for tranche in placement.tranches:
                if (tranche.conditional and tranche.label == "tranche two"
                    and (tranche.shares == shares or 2 * abs(tranche.shares - shares) < tranche.share_rounding)):
                    matches.append((tranche, notice.document_id, numbers, shares))
    if len(matches) != 1 or matches[0][0].approval_document_id is not None:
        return False
    tranche, notice_id, numbers, shares = matches[0]
    tranche.approval_document_id = doc.document_id
    tranche.approval_notice_id = notice_id
    tranche.approval_resolution_numbers = numbers
    tranche.approved_shares = shares
    return True


def _placement_terms(doc: Disclosure, text: str, support: str) -> Placement | None:
    if _COMMITMENTS.search(text) and "institutional placement" in text.casefold():
        price = _PRICE.search(text)
        tranches = [
            Tranche(_label(m["label"]), _shares(m["shares"]),
                    "subject to shareholder approval" in m.group().lower(),
                    bool(_RULE_7_1.search(m["terms"])))
            for m in _TRANCHE.finditer(text)
        ]
        if tranches or not support:
            return Placement(doc, "firm_commitments", Decimal(price["price"]) if price else None, tranches)

    price = _OFFER_TERMS_PRICE.search(support)
    if not price or "placement details" not in support.casefold():
        return None
    price_aud = Decimal(price["price"])
    if re.search(r"\bsingle\s*-\s*tranche placement\b", text, re.I):
        lot = _SINGLE_LOT.search(support)
        if lot and "indicative timetable" in support.casefold():
            return Placement(doc, "placement_announced", price_aud,
                             [Tranche("tranche one", _shares(lot["shares"]), False, bool(_RULE_7_1.search(text)))])

    gross = _OFFER_TERMS_GROSS.search(support)
    lots = list(_BULLET_LOT.finditer(support))
    if not gross or not re.search(r"\btwo-tranche placement\b", support, re.I):
        return None
    if [_label(m["label"]) for m in lots] != ["tranche one", "tranche two"]:
        return None
    tranches = []
    for lot in lots:
        number = Decimal(lot["number"])
        quantity = number * 1_000_000
        if quantity != int(quantity) or quantity <= 0:
            return None
        tranches.append(Tranche(_label(lot["label"]), int(quantity),
                                "shareholder approval" in lot["terms"].casefold(), bool(_RULE_7_1.search(lot["terms"])),
                                share_rounding=max(1, int(Decimal(1_000_000).scaleb(number.as_tuple().exponent)))))
    if tranches[0].conditional or not tranches[1].conditional:
        return None
    reference = _OFFER_REFERENCE.search(support)
    financing_date = _printed_date(reference["date"]) if reference else None
    if financing_date and not timedelta(0) <= doc.published - financing_date <= timedelta(days=30):
        financing_date = None
    return Placement(doc, "firm_commitments", price_aud, tranches, financing_date, Decimal(gross["amount"]) * 1_000_000)


def _quotation_reference(doc: Disclosure):
    if not doc.page_one.startswith("Appendix 2A -") or doc.category != "ISSUED CAPITAL":
        return None
    quoted = _QUOTED.search(" ".join(doc.page_one.split()))
    support = " ".join(doc.support_text.split())
    prior = _PRIOR_FILING.search(support)
    lot = _QUOTATION_TRANCHE.search(support)
    if not (quoted and prior and lot and quoted["code"] == doc.code
            and quoted["date"] == doc.published.strftime("%d/%m/%Y")):
        return None
    try:
        proposed_date = datetime.strptime(prior["date"], "%d-%b-%Y").date()
    except ValueError:
        return None
    return (doc.code, doc.published, proposed_date, _label(lot["label"]), _shares(quoted["shares"]))


def review_window(disclosures: list[Disclosure], as_of: date) -> dict:
    placements, ignored = [], []
    available = sorted((d for d in disclosures if d.published <= as_of),
                       key=lambda d: (d.published, str(d.document_id)))
    references = {}
    reference_ids = set()
    notices = []
    for doc in available:
        if key := _quotation_reference(doc):
            references.setdefault(key, []).append(doc.document_id)
            reference_ids.add(doc.document_id)
    for doc in available:
        if doc.document_id in reference_ids:
            continue
        text = " ".join(doc.page_one.split())
        support = " ".join(doc.support_text.split())
        candidates = [
            p for p in placements if p.source.code == doc.code and p.status in {"firm_commitments", "placement_announced"}
            and timedelta(0) < doc.published - p.source.published <= timedelta(days=120)
        ]
        headline = doc.headline.casefold()
        if doc.category == "NOTICE OF MEETING" and headline.startswith("notice of extraordinary general meeting"):
            notices.append(doc)
            continue
        if doc.category == "NOTICE OF MEETING" and headline == "results of meeting":
            for line in doc.support_text.splitlines():
                if approval := _APPROVAL.fullmatch(line):
                    if re.search(r"\bNot Carried\s*$", line, re.I):
                        continue
                    matches = [t for p in candidates for t in p.tranches
                               if t.conditional and t.label == _label(approval["label"])]
                    if len(matches) == 1 and matches[0].approval_document_id is None:
                        matches[0].approval_document_id = doc.document_id
                        matches[0].approval_resolution = approval["resolution"]
            continue
        if doc.category == "NOTICE OF MEETING" and headline.startswith("results of"):
            if not _grouped_approval(doc, notices, candidates):
                ignored.append({"evidence_id": doc.document_id, "reason": "unmapped_meeting_resolution"})
            continue
        if doc.category == "PERIODIC REPORTS" and "quarterly activities report" in text[:220].casefold():
            # Require both published share allocations, not just a nearby mention of a tranche.
            allocations = {(_label(m["label"]), _shares(m["shares"])) for m in _TRANCHE.finditer(support)}
            for receipt in _RECEIPT.finditer(support):
                matches = [t for p in candidates
                           if len(p.tranches) >= 2 and all((t.label, t.shares) in allocations for t in p.tranches)
                           for t in p.tranches if t.label == _label(receipt["label"])]
                if len(matches) == 1 and matches[0].issued_document_id is not None and matches[0].cash_document_id is None:
                    matches[0].cash_document_id = doc.document_id
                    matches[0].net_proceeds_aud = Decimal(receipt["amount"]) * 1_000_000
            for receipt in _REFERENCED_RECEIPT.finditer(support):
                lead = support[max(0, receipt.start() - 600):receipt.start()]
                follow = support[receipt.end():receipt.end() + 750]
                reference = _RECEIPT_REFERENCE.search(follow)
                tranche_refs = list(re.finditer(rf"\b{receipt['label']} of the placement\b", lead, re.I))
                if not reference or not tranche_refs or re.search(
                    r"\b(?:share purchase plan|entitlement offer|rights issue|separate placement)\b",
                    lead[tranche_refs[-1].end():] + " " + follow[:reference.start()], re.I,
                ):
                    continue
                matches = [t for p in candidates
                           if p.source.published == _printed_date(reference["date"])
                           and p.source.headline.casefold() == reference["title"].casefold()
                           for t in p.tranches if t.label == _label(receipt["label"])]
                if len(matches) == 1 and matches[0].issued_document_id is not None and matches[0].cash_document_id is None:
                    matches[0].cash_document_id = doc.document_id
                    matches[0].net_proceeds_aud = Decimal(receipt["amount"]) * 1_000_000
            continue
        if doc.category != "ISSUED CAPITAL":
            ignored.append({"evidence_id": doc.document_id, "reason": "not_a_capital_raising_document"})
            continue

        if re.match(r"^(?:(?:amended|revised|corrected|replacement|withdrawal of)\b|update\s*[-:])", headline):
            ignored.append({"evidence_id": doc.document_id, "reason": "revision_requires_review"})
            continue
        if headline.startswith("cancellation of"):
            cancellation = _CANCELLATION.search(text)
            matches = [] if not cancellation else [
                t for p in candidates for t in p.tranches
                if t.conditional and t.label == _label(cancellation["label"])
                and not t.share_rounding and t.shares == _shares(cancellation["shares"])
                and t.approval_resolution == cancellation["resolution"]
            ]
            if len(matches) == 1 and matches[0].issued_document_id is None and matches[0].cancelled_document_id is None:
                matches[0].cancelled_document_id = doc.document_id
            else:
                ignored.append({"evidence_id": doc.document_id, "reason": "no_unique_cancellable_tranche",
                                "candidate_count": len(matches)})
            continue
        if headline == "cleansing notice":
            issue = _DATED_ISSUE.search(text)
            terms = _ISSUE_TERMS.search(text, issue.end()) if issue else None
            matches = []
            if issue and terms and (not issue["issue_date"] or _printed_date(issue["issue_date"]) == doc.published):
                shares = _shares(issue["shares"])
                issue_date = _printed_date(terms["date"])
                for p in candidates:
                    if doc.published - p.source.published > timedelta(days=30) or p.price_aud != Decimal(terms["price"]):
                        continue
                    if terms["gross"] and p.gross_offer_aud is not None and p.gross_offer_aud != Decimal(terms["gross"]) * 1_000_000:
                        continue
                    if issue_date != p.source.published and not (
                        issue_date is not None and issue_date == p.financing_date and terms["gross"]
                        and p.gross_offer_aud == Decimal(terms["gross"]) * 1_000_000
                    ):
                        continue
                    for t in p.tranches:
                        if t.rule_7_1 and re.search(r"\blisting rules? 7\.", text, re.I) and not _RULE_7_1.search(text):
                            continue
                        if not t.conditional and (t.shares == shares or 2 * abs(t.shares - shares) < t.share_rounding):
                            matches.append(t)
            if len(matches) == 1 and matches[0].issued_document_id is None:
                matches[0].shares = shares
                matches[0].share_rounding = 0
                matches[0].issued_document_id = doc.document_id
            else:
                ignored.append({"evidence_id": doc.document_id, "reason": "no_unique_unissued_tranche",
                                "candidate_count": len(matches)})
            continue
        late = _LATE_ISSUE.match(doc.headline)
        if late or doc.headline.casefold().startswith("completion of placement"):
            issue = _ISSUED.search(text)
            if not issue:
                ignored.append({"evidence_id": doc.document_id, "reason": "actual_issue_quantity_not_confirmed"})
                continue
            shares = _shares(issue["shares"])
            issued_under_7_1 = bool(_RULE_7_1.search(text))
            matches = []
            for placement in candidates:
                for tranche in placement.tranches:
                    if tranche.shares != shares or (tranche.rule_7_1 and not issued_under_7_1):
                        continue
                    if not late and not tranche.conditional and doc.published - placement.source.published <= timedelta(days=30):
                        matches.append((tranche, None))
                    elif (late and tranche.conditional and tranche.label == _label(late["label"])
                          and tranche.approval_document_id is not None and tranche.cancelled_document_id is None):
                        key = (doc.code, doc.published, placement.source.published, tranche.label, shares)
                        matches.extend((tranche, ref) for ref in references.get(key, []))
            if len(matches) != 1 or matches[0][0].issued_document_id is not None:
                ignored.append({"evidence_id": doc.document_id, "reason": "no_unique_unissued_tranche",
                                "shares": shares, "candidate_count": len(matches)})
                continue
            tranche, reference_id = matches[0]
            tranche.issued_document_id = doc.document_id
            tranche.issue_reference_id = reference_id
            continue

        if placement := _placement_terms(doc, text, support):
            placements.append(placement)
        elif text.casefold().startswith("appendix 3b") and "a placement or other type of issue" in text.casefold():
            placements.append(Placement(doc, "proposed", None))
        else:
            ignored.append({"evidence_id": doc.document_id, "reason": "no_supported_placement_pattern"})

    return {
        "as_of": as_of.isoformat(),
        "placements": [
            {
                "id": f"{placement.source.code}:{placement.source.document_id}",
                "code": placement.source.code,
                "commitment_status": placement.status,
                "price_aud_per_share": str(placement.price_aud) if placement.price_aud is not None else None,
                "source_evidence_id": placement.source.document_id,
                "cash_receipt": _placement_cash_status(placement.tranches),
                "tranches": [
                    {
                        "label": t.label, "shares": t.shares,
                        "shares_are_approximate": bool(t.share_rounding),
                        "status": "cancelled" if t.cancelled_document_id is not None else
                        "shares_issued" if t.issued_document_id is not None else
                        "approved_to_issue" if t.approval_document_id is not None else
                        "awaiting_shareholder_approval" if t.conditional else placement.status,
                        "issue_evidence_id": t.issued_document_id,
                        "issue_reference_evidence_id": t.issue_reference_id,
                        "approval_evidence_id": t.approval_document_id,
                        "approval_notice_evidence_id": t.approval_notice_id,
                        "approval_resolution_numbers": list(t.approval_resolution_numbers),
                        "approved_shares": t.approved_shares,
                        "cancellation_evidence_id": t.cancelled_document_id,
                        "cash_receipt": "confirmed" if t.cash_document_id is not None else "not_confirmed",
                        "cash_evidence_id": t.cash_document_id,
                        "net_proceeds_aud": format(t.net_proceeds_aud.normalize(), "f") if t.net_proceeds_aud is not None else None,
                    }
                    for t in placement.tranches
                ],
            }
            for placement in placements
        ],
        "ignored": ignored,
    }


def _placement_cash_status(tranches: list[Tranche]) -> str:
    confirmed = sum(t.cash_document_id is not None for t in tranches)
    if not confirmed:
        return "not_confirmed"
    return "confirmed" if confirmed == len(tranches) else "partially_confirmed"


def load_disclosures(session: Session, records: list[dict], pilot_root: Path) -> list[Disclosure]:
    """Resolve an explicit fixture list by hash, then verify the original PDFs."""
    disclosures = []
    hashes = set()
    for record in records:
        digest = record["sha256"]
        if digest in hashes:
            raise ValueError(f"duplicate fixture document: {digest}")
        hashes.add(digest)
        code, published = record["code"], date.fromisoformat(record["published"])
        external_metadata = False
        if "pilot_pdf" in record:
            path = (pilot_root / record["pilot_pdf"]).resolve()
            if not path.is_relative_to(pilot_root.resolve()):
                raise ValueError(f"PDF outside pilot folder: {path}")
            evidence_id = record["evidence_id"]
            external_metadata = True
        else:
            doc, ann = session.query(EvidenceDocument, Announcement).join(
                Stock, EvidenceDocument.stock_id == Stock.id,
            ).outerjoin(Announcement, EvidenceDocument.announcement_id == Announcement.id).filter(
                EvidenceDocument.file_hash_sha256 == digest, Stock.code == code,
            ).one()
            evidence_id = doc.id
            path = Path(doc.local_original_path or doc.raw_storage_path or "")
            if ann is None and doc.announcement_id is None and doc.source_type == "historical_baseline":
                external_metadata = True
            elif (ann is None or ann.stock_id != doc.stock_id or not ann.url
                  or ann.ann_id.startswith("historical:") or ann.ann_date.date() != published):
                raise ValueError(f"unverified publication metadata: {evidence_id}")
            else:
                category, headline = ann.document_category, ann.headline
        if not path.is_file() or sha256_file(path) != digest:
            raise ValueError(f"original PDF missing or hash mismatch: {evidence_id}")
        pages = PdfReader(path).pages
        text = pages[0].extract_text() or ""
        if not text.strip():
            raise ValueError(f"first page has no extracted text: {evidence_id}")
        if external_metadata:
            printed = " ".join(text.split())[:300]
            formats = (f"{published.day} {published:%B %Y}", published.strftime("%B %d, %Y"))
            url = record.get("source_url", "")
            archive_notice = (record["category"] == "NOTICE OF MEETING"
                              and record["headline"].casefold().startswith("notice of extraordinary general meeting")
                              and url.startswith(f"https://announcements.asx.com.au/asxpdf/{published:%Y%m%d}/pdf/"))
            if not url.startswith("https://") or not (archive_notice or any(
                re.search(rf"\b{re.escape(value)}\b", printed) for value in formats
            )):
                raise ValueError(f"publication date not verified against the PDF header: {evidence_id}")
            category, headline = record["category"], record["headline"]
        indexes = record.get("support_pages", [])
        if any(not 1 <= i <= len(pages) for i in indexes):
            raise ValueError(f"support page outside PDF: {evidence_id}")
        mode = ("layout" if category == "NOTICE OF MEETING" and headline.casefold() == "results of meeting"
                else "plain")
        support = "\n".join(pages[i - 1].extract_text(extraction_mode=mode) or "" for i in indexes)
        disclosures.append(Disclosure(code, published, evidence_id, category, headline, text, support))
    return disclosures
