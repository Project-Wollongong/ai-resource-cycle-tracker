from dataclasses import replace
from datetime import date

import pytest

from app.services.financing_replay import Disclosure, review_window


COMMITMENT = Disclosure(
    "MEK", date(2026, 9, 25), 110, "ISSUED CAPITAL", "Institutional Placement",
    "Institutional Placement. We received firm commitments for a two-tranche placement. "
    "The placement was at $0.10 per share. The first lot "
    '(329,815,836 shares under ASX Listing Rule 7.1) (“Tranche One”) and '
    '(94,184,164 shares), subject to shareholder approval (“Tranche Two”). '
    "Indicative settlement date: 30 September 2026.",
)
ISSUANCE = Disclosure(
    "MEK", date(2026, 10, 1), 106, "ISSUED CAPITAL", "Completion of Placement and Cleansing Statement",
    "The notice relates to the issue today of 329,815,836 fully paid ordinary shares. "
    "The shares were issued under ASX Listing Rule 7.1.",
)
QUARTERLY = Disclosure(
    "MEK", date(2026, 10, 29), 269, "PERIODIC REPORTS", "Quarterly Activities Report",
    "29 October 2026 September 2026 Quarterly Activities Report",
    COMMITMENT.page_one + " Tranche One completed on 25 September 2026, "
    "with net proceeds of $30M received during the quarter.",
)
APPROVAL = Disclosure(
    "MEK", date(2026, 11, 24), 218, "NOTICE OF MEETING", "Results of Meeting", "Results of Meeting",
    "4 APPROVAL TO ISSUE OPTIONS  P  25  75  Not Carried\n"
    "6 APPROVAL TO ISSUE TRANCHE 2 PLACEMENT SHARES  P  99  1  Carried",
)
SECOND_ISSUE = Disclosure(
    "MEK", date(2026, 12, 1), "6A1358273", "ISSUED CAPITAL", "Completion of Tranche 2 Placement and Cleansing Notice",
    "Notice relating to the issue today of 94,184,164 fully paid ordinary shares following shareholder approval.",
)
QUOTATION = Disclosure(
    "MEK", date(2026, 12, 1), "6A1358271", "ISSUED CAPITAL", "Application for quotation of securities",
    "Appendix 2A - Application for quotation of securities\nMEK ORDINARY FULLY PAID 94,184,164 01/12/2026",
    "Previous Appendix 3B details: Announcement Date and Time 25-Sep-2026 09:26 "
    "Announcement Title New - Proposed issue of securities - MEK Selected Appendix 3B to submit quotation request "
    "A placement or other type of issue. Issue of Tranche 2 Placement shares following shareholder approval. "
    "Cash consideration: Yes.",
)


def test_actual_issuance_only_updates_the_matching_tranche_on_publication():
    documents = [ISSUANCE, COMMITMENT]
    before = review_window(documents, date(2026, 9, 30))["placements"][0]
    after = review_window(documents, ISSUANCE.published)["placements"][0]
    assert before["id"] == after["id"] == "MEK:110"
    assert before["price_aud_per_share"] == "0.10"
    assert [lot["status"] for lot in before["tranches"]] == ["firm_commitments", "awaiting_shareholder_approval"]
    assert [lot["status"] for lot in after["tranches"]] == ["shares_issued", "awaiting_shareholder_approval"]
    assert after["tranches"][0]["issue_evidence_id"] == 106
    assert after["cash_receipt"] == after["tranches"][0]["cash_receipt"] == "not_confirmed"


@pytest.mark.parametrize("issue", [
    replace(ISSUANCE, code="OTHER"),
    replace(ISSUANCE, page_one=ISSUANCE.page_one.replace("329,815,836", "329,815,837")),
    replace(ISSUANCE, page_one=ISSUANCE.page_one.replace("7.1.", "7.1A.")),
])
def test_unmatched_issuance_does_not_advance_the_deal(issue):
    result = review_window([COMMITMENT, issue], issue.published)
    assert result["placements"][0]["tranches"][0]["issue_evidence_id"] is None
    assert result["ignored"][0]["reason"] == "no_unique_unissued_tranche"


def test_matching_multiple_deals_does_not_pick_one_arbitrarily():
    duplicate_lot = replace(COMMITMENT, document_id=123, published=date(2026, 9, 26))
    result = review_window([COMMITMENT, duplicate_lot, ISSUANCE], ISSUANCE.published)
    assert result["ignored"][0]["candidate_count"] == 2
    assert all(not p["tranches"][0]["issue_evidence_id"] for p in result["placements"])


def test_proposed_securities_and_construction_placement_are_not_issuance():
    today = date(2026, 11, 5)
    result = review_window([
        Disclosure("HAS", today, 211, "ISSUED CAPITAL", "Proposed issue of securities",
                   "Appendix 3B - Proposed issue. A placement or other type of issue."),
        Disclosure("BMN", today, 36, "PROGRESS REPORT", "Construction update",
                   "Aggregate was stockpiled ahead of placement."),
    ], today)
    assert [p["commitment_status"] for p in result["placements"]] == ["proposed"]
    assert result["placements"][0]["cash_receipt"] == "not_confirmed"
    assert result["ignored"] == [{"evidence_id": 36, "reason": "not_a_capital_raising_document"}]


def test_release_cutoffs_keep_approval_issuance_and_cash_separate():
    docs = [SECOND_ISSUE, QUARTERLY, QUOTATION, APPROVAL, COMMITMENT, ISSUANCE]
    before_report = review_window(docs, date(2026, 10, 28))["placements"][0]
    on_report = review_window(docs, QUARTERLY.published)["placements"][0]
    assert before_report["cash_receipt"] == "not_confirmed"
    assert on_report["cash_receipt"] == "partially_confirmed"
    first, second = on_report["tranches"]
    assert (first["cash_evidence_id"], first["net_proceeds_aud"]) == (269, "30000000")
    assert first["issue_evidence_id"] == 106
    assert second["status"] == "awaiting_shareholder_approval"
    approval = review_window(docs, APPROVAL.published)["placements"][0]["tranches"][1]
    assert approval["status"] == "approved_to_issue"
    assert approval["approval_evidence_id"] == 218
    assert approval["issue_evidence_id"] is None
    issue = review_window(docs, SECOND_ISSUE.published)["placements"][0]["tranches"][1]
    assert issue["status"] == "shares_issued"
    assert issue["issue_evidence_id"] == "6A1358273"
    assert issue["issue_reference_evidence_id"] == "6A1358271"
    assert issue["cash_receipt"] == "not_confirmed"


@pytest.mark.parametrize("approval,quotation", [
    (replace(APPROVAL, support_text=APPROVAL.support_text + " Not Carried"), QUOTATION),
    (replace(APPROVAL, support_text="5 RATIFICATION OF PRIOR ISSUE OF TRANCHE 1  P  99  1  Carried"), QUOTATION),
    (APPROVAL, replace(QUOTATION, support_text=QUOTATION.support_text.replace("25-Sep", "24-Sep"))),
    (APPROVAL, replace(QUOTATION, page_one=QUOTATION.page_one.replace("94,184,164", "94,184,165"))),
    (APPROVAL, replace(QUOTATION, published=date(2026, 12, 2))),
])
def test_conditional_issuance_needs_matching_approval_and_quotation(approval, quotation):
    result = review_window([COMMITMENT, approval, quotation, SECOND_ISSUE], SECOND_ISSUE.published)
    assert result["placements"][0]["tranches"][1]["issue_evidence_id"] is None


@pytest.mark.parametrize("support", [
    QUARTERLY.support_text.replace("received during", "expected during"),
    QUARTERLY.support_text.replace("329,815,836", "329,815,837"),
])
def test_receipt_requires_explicit_wording_and_matching_allocations(support):
    report = replace(QUARTERLY, support_text=support)
    result = review_window([COMMITMENT, ISSUANCE, report], report.published)
    assert result["placements"][0]["cash_receipt"] == "not_confirmed"


TWO_LOTS = Disclosure(
    "ABC", date(2025, 6, 24), "offer", "ISSUED CAPITAL", "Successful $55M Placement",
    "Successful $55M Placement",
    "Placement Details. Received firm commitments for $55.0 million in a two-tranche Placement. "
    "Tranche 1 – approximately 142.8 million New Shares under Listing Rules 7.1 and 7.1A; "
    "Tranche 2 – approximately 40.5 million New Shares conditional upon receipt of shareholder approval. "
    "The Placement price of $0.30 per New Share. For details see the Equity Raise Presentation released "
    "to the ASX on 20 June 2025.",
)
DATED_NOTICE = Disclosure(
    "ABC", date(2025, 6, 30), "issue", "ISSUED CAPITAL", "Cleansing Notice",
    "The company has today issued 142,800,000 new fully paid ordinary shares at a price of $0.30 per New Share "
    "to investors pursuant to a $55.0 million institutional placement announced on 20 June 2025.",
)
REFERENCED_QUARTER = Disclosure(
    "ABC", date(2025, 7, 21), "receipt", "PERIODIC REPORTS", "Quarterly Activities Report",
    "21 July 2025 Quarterly Activities Report",
    "Tranche 1 of the Placement was completed. Net proceeds of $40.5 million from Tranche 1 were received "
    "during the Quarter. For further details see ASX announcement “Successful $55M Placement” dated 24 June 2025. "
    "The company also launched a Share Purchase Plan.",
)


def test_multi_page_terms_and_referenced_receipt_update_only_first_lot():
    docs = [REFERENCED_QUARTER, DATED_NOTICE, TWO_LOTS]
    before_issue = review_window(docs, date(2025, 6, 29))["placements"][0]
    assert before_issue["tranches"][0]["shares_are_approximate"]
    before_receipt = review_window(docs, date(2025, 7, 20))["placements"][0]
    assert not before_receipt["tranches"][0]["shares_are_approximate"]
    assert before_receipt["cash_receipt"] == "not_confirmed"
    first, second = review_window(docs, REFERENCED_QUARTER.published)["placements"][0]["tranches"]
    assert (first["shares"], first["issue_evidence_id"], first["cash_evidence_id"]) == (142800000, "issue", "receipt")
    assert first["net_proceeds_aud"] == "40500000"
    assert second["status"] == "awaiting_shareholder_approval"
    assert second["cash_receipt"] == "not_confirmed"


@pytest.mark.parametrize("old,new", [
    ("20 June", "19 June"), ("$0.30", "$0.31"), ("$55.0", "$50.0"),
    ("142,800,000", "142,950,000"), ("has today issued", "expects to issue"),
])
def test_cleansing_notice_does_not_match_if_terms_conflict(old, new):
    notice = replace(DATED_NOTICE, page_one=DATED_NOTICE.page_one.replace(old, new))
    result = review_window([TWO_LOTS, notice], notice.published)
    assert result["placements"][0]["tranches"][0]["issue_evidence_id"] is None


@pytest.mark.parametrize("old,new", [
    ("24 June", "23 June"), ("Successful $55M Placement", "Separate Placement"),
    ("were received", "were expected"), ("was completed.", "was completed. Share Purchase Plan followed."),
])
def test_referenced_receipt_keeps_unrelated_or_unconfirmed_cash_out(old, new):
    report = replace(REFERENCED_QUARTER, support_text=REFERENCED_QUARTER.support_text.replace(old, new))
    result = review_window([TWO_LOTS, DATED_NOTICE, report], report.published)
    assert result["placements"][0]["cash_receipt"] == "not_confirmed"


def test_duplicate_notice_does_not_replace_original_evidence():
    duplicate = replace(DATED_NOTICE, document_id="repeat", published=date(2025, 7, 1))
    result = review_window([TWO_LOTS, DATED_NOTICE, duplicate], duplicate.published)
    assert result["placements"][0]["tranches"][0]["issue_evidence_id"] == "issue"


def test_cancellation_requires_earlier_approval_and_prevents_a_late_issue():
    cancellation = Disclosure(
        "MEK", date(2026, 11, 30), "cancel", "ISSUED CAPITAL", "Cancellation of Tranche 2 Placement",
        "The board has resolved not to proceed with the issue of up to 94,184,164 Tranche 2 Placement Shares "
        "previously proposed under Resolution 6.",
    )
    docs = [COMMITMENT, ISSUANCE, APPROVAL, cancellation, QUOTATION, SECOND_ISSUE]
    first, second = review_window(docs, SECOND_ISSUE.published)["placements"][0]["tranches"]
    assert first["status"] == "shares_issued"
    assert second["status"] == "cancelled"
    assert second["cancellation_evidence_id"] == "cancel"
    assert second["issue_evidence_id"] is None
    without_approval = review_window([COMMITMENT, cancellation], cancellation.published)
    assert without_approval["placements"][0]["tranches"][1]["status"] == "awaiting_shareholder_approval"
    assert without_approval["ignored"][0]["reason"] == "no_unique_cancellable_tranche"


def test_explicit_revision_is_flagged_rather_than_creating_a_second_deal():
    revision = replace(TWO_LOTS, document_id="revision", published=date(2025, 6, 25),
                       headline="Update - Successful $55M Placement")
    result = review_window([TWO_LOTS, revision], revision.published)
    assert len(result["placements"]) == 1
    assert result["ignored"] == [{"evidence_id": "revision", "reason": "revision_requires_review"}]


GROUPED_NOTICE = Disclosure(
    "ABC", date(2025, 7, 10), "agenda", "NOTICE OF MEETING", "Notice of Extraordinary General Meeting",
    "The Extraordinary General Meeting will be held on Wednesday 20 August 2025 at 11.00am.",
    "As announced on 24 June 2025, the company received commitments in a two-tranche placement. "
    "As part of the second tranche of the Placement, a total of 40,533,334 New Shares will be issued subject "
    "to shareholder approval as follows: under Resolution 2; and related parties under Resolutions 3 to 5.",
)
GROUPED_RESULT = Disclosure(
    "ABC", date(2025, 8, 20), "poll", "NOTICE OF MEETING", "Results of Extraordinary General Meeting",
    "Results of 20 August 2025 Extraordinary General Meeting. "
    "All resolutions were carried and decided by way of a poll.",
    "1 Ratification of issue of Tranche 1 LR 7.1 Shares Ordinary 8 "
    "2 Issue of Tranche 2 LR 7.1 Shares Ordinary 8 "
    "3 Issue of shares to Director A Ordinary 8 "
    "4 Issue of shares to Director B Ordinary 8 "
    "5 Issue of shares to a major shareholder Ordinary 8",
)


def test_grouped_approval_requires_published_result_and_retains_its_scope():
    docs = [TWO_LOTS, GROUPED_NOTICE, GROUPED_RESULT]
    before = review_window(docs, date(2025, 8, 19))["placements"][0]["tranches"][1]
    assert before["status"] == "awaiting_shareholder_approval"
    first, second = review_window(docs, GROUPED_RESULT.published)["placements"][0]["tranches"]
    assert first["approval_evidence_id"] is None
    assert second["status"] == "approved_to_issue"
    assert second["approval_evidence_id"] == "poll"
    assert second["approval_notice_evidence_id"] == "agenda"
    assert second["approval_resolution_numbers"] == [2, 3, 4, 5]
    assert second["approved_shares"] == 40533334
    assert second["issue_evidence_id"] is None and second["cash_receipt"] == "not_confirmed"


@pytest.mark.parametrize("notice,result", [
    (None, GROUPED_RESULT),
    (replace(GROUPED_NOTICE, page_one=GROUPED_NOTICE.page_one.replace("20 August", "21 August")), GROUPED_RESULT),
    (replace(GROUPED_NOTICE, support_text=GROUPED_NOTICE.support_text.replace("24 June", "23 June")), GROUPED_RESULT),
    (replace(GROUPED_NOTICE, support_text=GROUPED_NOTICE.support_text.replace("40,533,334", "41,533,334")), GROUPED_RESULT),
    (GROUPED_NOTICE, replace(GROUPED_RESULT, page_one=GROUPED_RESULT.page_one.replace("All", "Some"))),
    (GROUPED_NOTICE, replace(GROUPED_RESULT, support_text=GROUPED_RESULT.support_text.split("5 Issue")[0])),
    (GROUPED_NOTICE, replace(GROUPED_RESULT, support_text=GROUPED_RESULT.support_text + " Not Carried")),
])
def test_incomplete_grouped_approval_is_not_promoted(notice, result):
    docs = [TWO_LOTS, result] + ([notice] if notice else [])
    replay = review_window(docs, result.published)
    assert replay["placements"][0]["tranches"][1]["status"] == "awaiting_shareholder_approval"
    assert replay["ignored"] == [{"evidence_id": "poll", "reason": "unmapped_meeting_resolution"}]
