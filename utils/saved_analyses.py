"""File-backed per-user saved analyses & shareable reports store.

Each saved analysis is stored as JSON under `<base_dir>/<user_id>/<analysis_id>.json`
and preserves:
  - name, dataset reference, row/column counts
  - exploration state (filters, search, sort, selected columns)
  - custom/selected chart configurations
  - narrative insights & data-quality summary snapshot
  - private-by-default share token (can be enabled or revoked anytime)

Also provides safe CSV and standalone HTML report exports.
"""
from __future__ import annotations

import csv
import html
import io
import json
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SavedAnalysisStore:
    """Isolated per-user JSON store for saved analyses & share links."""

    def __init__(self, base_dir: Path | str):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _user_dir(self, user_id: str) -> Path:
        safe = "".join(c for c in str(user_id) if c.isalnum() or c in ("-", "_"))
        if not safe:
            raise ValueError("Invalid user identifier.")
        d = self.base_dir / safe
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _path_for(self, user_id: str, analysis_id: str) -> Path:
        safe_id = "".join(c for c in str(analysis_id) if c.isalnum() or c in ("-", "_"))
        if not safe_id:
            raise ValueError("Invalid analysis identifier.")
        return self._user_dir(user_id) / f"{safe_id}.json"

    def save(
        self,
        user_id: str,
        *,
        name: str,
        filename: str,
        row_count: int = 0,
        column_count: int = 0,
        exploration: Optional[Dict[str, Any]] = None,
        chart_config: Optional[Dict[str, Any]] = None,
        insights: Optional[List[Dict[str, Any]]] = None,
        quality_summary: Optional[Dict[str, Any]] = None,
        analysis_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Analysis name is required.")

        aid = analysis_id or uuid.uuid4().hex[:16]
        now = _now_iso()
        record = {
            "id": aid,
            "owner_id": str(user_id),
            "name": clean_name[:120],
            "filename": str(filename or "dataset"),
            "row_count": int(row_count or 0),
            "column_count": int(column_count or 0),
            "exploration": exploration or {},
            "chart_config": chart_config or {},
            "insights": insights or [],
            "quality_summary": quality_summary or {},
            "is_shared": False,
            "share_token": None,
            "created_at": now,
            "updated_at": now,
        }
        path = self._path_for(user_id, aid)
        path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        return record

    def list_for_user(self, user_id: str) -> List[Dict[str, Any]]:
        udir = self._user_dir(user_id)
        items: List[Dict[str, Any]] = []
        for p in udir.glob("*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if data.get("owner_id") == str(user_id):
                    items.append(data)
            except Exception:
                continue
        items.sort(key=lambda r: r.get("updated_at", ""), reverse=True)
        return items

    def get(self, user_id: str, analysis_id: str) -> Optional[Dict[str, Any]]:
        path = self._path_for(user_id, analysis_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if data.get("owner_id") != str(user_id):
            return None
        return data

    def rename(self, user_id: str, analysis_id: str, new_name: str) -> Optional[Dict[str, Any]]:
        record = self.get(user_id, analysis_id)
        if not record:
            return None
        clean = (new_name or "").strip()
        if not clean:
            raise ValueError("New name cannot be empty.")
        record["name"] = clean[:120]
        record["updated_at"] = _now_iso()
        self._path_for(user_id, analysis_id).write_text(json.dumps(record, indent=2), encoding="utf-8")
        return record

    def delete(self, user_id: str, analysis_id: str) -> bool:
        path = self._path_for(user_id, analysis_id)
        if not path.is_file():
            return False
        record = self.get(user_id, analysis_id)
        if not record:
            return False
        path.unlink(missing_ok=True)
        return True

    def enable_share(self, user_id: str, analysis_id: str) -> Optional[Dict[str, Any]]:
        record = self.get(user_id, analysis_id)
        if not record:
            return None
        if not record.get("share_token"):
            record["share_token"] = secrets.token_urlsafe(24)
        record["is_shared"] = True
        record["updated_at"] = _now_iso()
        self._path_for(user_id, analysis_id).write_text(json.dumps(record, indent=2), encoding="utf-8")
        return record

    def revoke_share(self, user_id: str, analysis_id: str) -> Optional[Dict[str, Any]]:
        record = self.get(user_id, analysis_id)
        if not record:
            return None
        record["is_shared"] = False
        record["share_token"] = None
        record["updated_at"] = _now_iso()
        self._path_for(user_id, analysis_id).write_text(json.dumps(record, indent=2), encoding="utf-8")
        return record

    def get_by_share_token(self, token: str) -> Optional[Dict[str, Any]]:
        clean = (token or "").strip()
        if not clean:
            return None
        for udir in self.base_dir.iterdir():
            if not udir.is_dir():
                continue
            for p in udir.glob("*.json"):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if data.get("is_shared") and secrets.compare_digest(str(data.get("share_token") or ""), clean):
                    return data
        return None


def render_report_html(record: Dict[str, Any]) -> str:
    """Render a clean, standalone, readable HTML report export."""
    name = html.escape(str(record.get("name", "Saved Analysis")))
    filename = html.escape(str(record.get("filename", "dataset")))
    created = html.escape(str(record.get("created_at", "")))
    rows = int(record.get("row_count", 0))
    cols = int(record.get("column_count", 0))
    q = record.get("quality_summary") or {}
    insights = record.get("insights") or []
    exp = record.get("exploration") or {}
    filters = exp.get("filters") or []

    filter_html = "".join(
        f"<li><code>{html.escape(str(f.get('column','')))}</code> "
        f"{html.escape(str(f.get('operator','')))} "
        f"<strong>{html.escape(str(f.get('value','')))}</strong></li>"
        for f in filters
    ) or "<li>None applied</li>"

    insight_html = "".join(
        f"<div class='card'><strong>{html.escape(str(i.get('column','')))}</strong>"
        f"<p>Min: {html.escape(str(i.get('min','')))} &middot; "
        f"Avg: {html.escape(str(i.get('avg','')))} &middot; "
        f"Max: {html.escape(str(i.get('max','')))}</p>"
        f"<p class='muted'>{html.escape(str(i.get('trend','')))}</p></div>"
        for i in insights
    ) or "<p class='muted'>No narrative insights saved.</p>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>{name} — clearlytics report</title>
<style>
  body {{ font-family: Inter, system-ui, sans-serif; max-width: 860px; margin: 2rem auto; padding: 0 1.25rem; color: #0f172a; line-height: 1.55; }}
  h1 {{ margin-bottom: 0.25rem; letter-spacing: -0.03em; }}
  .muted {{ color: #64748b; font-size: 0.9rem; }}
  .kpis {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 0.75rem; margin: 1.5rem 0; }}
  .kpi, .card {{ border: 1px solid #e2e8f0; border-radius: 12px; padding: 0.9rem 1rem; background: #f8fafc; margin-bottom: 0.75rem; }}
  .kpi small {{ color: #64748b; display: block; }}
  .kpi strong {{ font-size: 1.35rem; }}
  code {{ background: #e2e8f0; padding: 0.1rem 0.35rem; border-radius: 5px; font-size: 0.85em; }}
</style>
</head>
<body>
  <h1>{name}</h1>
  <p class="muted">Source dataset: <strong>{filename}</strong> &middot; Generated {created}</p>
  <div class="kpis">
    <div class="kpi"><small>Rows</small><strong>{rows}</strong></div>
    <div class="kpi"><small>Columns</small><strong>{cols}</strong></div>
    <div class="kpi"><small>Quality score</small><strong>{html.escape(str(q.get('quality_score', 'N/A')))}</strong></div>
    <div class="kpi"><small>Missing %</small><strong>{html.escape(str(q.get('missing_pct', 'N/A')))}%</strong></div>
  </div>
  <h2>Saved filters</h2>
  <ul>{filter_html}</ul>
  <h2>Narrative insights</h2>
  {insight_html}
</body>
</html>"""


def render_report_csv(record: Dict[str, Any]) -> str:
    """Export report insights & metadata summary as CSV text."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["analysis_name", "filename", "row_count", "column_count", "quality_score", "missing_pct", "duplicate_rows"])
    q = record.get("quality_summary") or {}
    writer.writerow([
        record.get("name", ""),
        record.get("filename", ""),
        record.get("row_count", 0),
        record.get("column_count", 0),
        q.get("quality_score", ""),
        q.get("missing_pct", ""),
        q.get("duplicate_rows", ""),
    ])
    writer.writerow([])
    writer.writerow(["column", "min", "avg", "max", "trend"])
    for item in (record.get("insights") or []):
        writer.writerow([
            item.get("column", ""),
            item.get("min", ""),
            item.get("avg", ""),
            item.get("max", ""),
            item.get("trend", ""),
        ])
    return buf.getvalue()
