"""Tests for saved analyses store, permissions, sharing, and exports."""
from __future__ import annotations

from utils.saved_analyses import (
    SavedAnalysisStore,
    render_report_csv,
    render_report_html,
)


def test_save_list_open_rename_delete_and_isolation(tmp_path):
    store = SavedAnalysisStore(tmp_path)

    rec = store.save(
        "user-a",
        name="Q4 Sales",
        filename="sales_q4.csv",
        row_count=120,
        column_count=6,
        exploration={"filters": [{"column": "region", "operator": "eq", "value": "West"}]},
        insights=[{"column": "revenue", "min": 10, "avg": 50, "max": 100, "trend": "Up"}],
        quality_summary={"quality_score": 96.5, "missing_pct": 0.4, "duplicate_rows": 0},
    )
    aid = rec["id"]

    # Owner can list, get, rename
    assert len(store.list_for_user("user-a")) == 1
    assert store.get("user-a", aid)["name"] == "Q4 Sales"

    renamed = store.rename("user-a", aid, "Q4 Sales Final")
    assert renamed["name"] == "Q4 Sales Final"

    # Another user CANNOT read, rename, share, revoke, or delete user-a's private analysis
    assert store.list_for_user("user-b") == []
    assert store.get("user-b", aid) is None
    assert store.rename("user-b", aid, "Hijacked") is None
    assert store.enable_share("user-b", aid) is None
    assert store.delete("user-b", aid) is False

    # Owner can export HTML and CSV safely
    html_out = render_report_html(renamed)
    assert "Q4 Sales Final" in html_out
    assert "sales_q4.csv" in html_out
    assert "96.5" in html_out

    csv_out = render_report_csv(renamed)
    assert "Q4 Sales Final" in csv_out
    assert "revenue" in csv_out

    # Owner can delete
    assert store.delete("user-a", aid) is True
    assert store.get("user-a", aid) is None


def test_share_links_private_by_default_and_revocable(tmp_path):
    store = SavedAnalysisStore(tmp_path)
    rec = store.save("owner-1", name="Private Report", filename="data.csv")
    aid = rec["id"]

    # Private by default
    assert rec["is_shared"] is False
    assert rec["share_token"] is None

    # Enable share
    shared = store.enable_share("owner-1", aid)
    token = shared["share_token"]
    assert shared["is_shared"] is True
    assert token

    fetched = store.get_by_share_token(token)
    assert fetched is not None
    assert fetched["id"] == aid

    # Revoke share immediately invalidates token
    store.revoke_share("owner-1", aid)
    assert store.get_by_share_token(token) is None
