"""Tests for workspaces, viewer/editor/owner permissions, and comments."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

import app as clearlytics_app
from utils.workspaces import (
    WorkspacePermissionError,
    WorkspaceService,
    can_comment,
    can_edit,
    can_manage_members,
    can_view,
    has_permission,
    normalize_role,
)


class FakeDB:
    """In-memory relational mock for WorkspaceService PostgreSQL queries."""

    def __init__(self, schema_ready: bool = True):
        self.schema_ready = schema_ready
        self.schema_ddl_runs = 0
        self.users = {}          # id -> {id, email, full_name}
        self.workspaces = {}     # id -> {id, name, description, owner_id, created_at, updated_at}
        self.members = {}        # (workspace_id, user_id) -> {workspace_id, user_id, role, added_at}
        self.analyses = {}       # (workspace_id, owner_id, analysis_id) -> dict
        self.comments = {}       # id -> dict

    def add_user(self, email: str, full_name: str = "") -> str:
        uid = str(uuid.uuid4())
        self.users[uid] = {"id": uid, "email": email.lower(), "full_name": full_name}
        return uid

    def connect(self):
        return _FakeConn(self)


class _FakeConn:
    def __init__(self, db: FakeDB):
        self.db = db
        self.closed = False

    def cursor(self):
        return _FakeCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self.closed = True


class _FakeCursor:
    def __init__(self, db: FakeDB):
        self.db = db
        self._results = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, sql: str, params=()):
        q = " ".join(sql.split())
        self._results = []
        self.rowcount = 0

        if "to_regclass('public.workspaces')" in q:
            self._results = [{"ready": self.db.schema_ready}]
            return

        if "CREATE TABLE IF NOT EXISTS public.workspaces" in q:
            self.db.schema_ready = True
            self.db.schema_ddl_runs += 1
            return

        if q.startswith("SELECT role FROM workspace_members"):
            wid, uid = params
            m = self.db.members.get((wid, uid))
            self._results = [{"role": m["role"]}] if m else []
            return

        if q.startswith("INSERT INTO workspaces"):
            name, desc, owner_id = params
            wid = str(uuid.uuid4())
            now = datetime.now(timezone.utc)
            ws = {
                "id": wid,
                "name": name,
                "description": desc,
                "owner_id": owner_id,
                "created_at": now,
                "updated_at": now,
            }
            self.db.workspaces[wid] = ws
            self._results = [dict(ws)]
            self.rowcount = 1
            return

        if q.startswith("INSERT INTO workspace_members") and "DO UPDATE" not in q:
            wid, uid, = params
            self.db.members[(wid, uid)] = {
                "workspace_id": wid,
                "user_id": uid,
                "role": "owner",
                "added_at": datetime.now(timezone.utc),
            }
            self.rowcount = 1
            return

        if q.startswith("INSERT INTO workspace_members") and "DO UPDATE" in q:
            wid, uid, role = params
            self.db.members[(wid, uid)] = {
                "workspace_id": wid,
                "user_id": uid,
                "role": role,
                "added_at": datetime.now(timezone.utc),
            }
            self.rowcount = 1
            return

        if "FROM workspaces w JOIN workspace_members wm" in q and "WHERE wm.user_id = %s" in q:
            (uid,) = params
            rows = []
            for (wid, m_uid), m in self.db.members.items():
                if m_uid == uid and wid in self.db.workspaces:
                    ws = dict(self.db.workspaces[wid])
                    ws["role"] = m["role"]
                    ws["member_count"] = sum(1 for (w, _) in self.db.members if w == wid)
                    ws["analysis_count"] = sum(1 for (w, _, _) in self.db.analyses if w == wid)
                    rows.append(ws)
            self._results = rows
            return

        if "FROM workspaces w JOIN workspace_members wm" in q and "WHERE w.id = %s AND wm.user_id = %s" in q:
            wid, uid = params
            m = self.db.members.get((wid, uid))
            ws = self.db.workspaces.get(wid)
            if m and ws:
                d = dict(ws)
                d["role"] = m["role"]
                self._results = [d]
            return

        if q.startswith("DELETE FROM workspaces WHERE id = %s"):
            (wid,) = params
            if wid in self.db.workspaces:
                del self.db.workspaces[wid]
                self.db.members = {k: v for k, v in self.db.members.items() if k[0] != wid}
                self.db.analyses = {k: v for k, v in self.db.analyses.items() if k[0] != wid}
                self.db.comments = {k: v for k, v in self.db.comments.items() if v["workspace_id"] != wid}
                self.rowcount = 1
            return

        if q.startswith("SELECT id, email, full_name FROM users WHERE email = %s"):
            (email,) = params
            for u in self.db.users.values():
                if u["email"] == email:
                    self._results = [dict(u)]
                    return
            return

        if "FROM workspace_members wm JOIN users u" in q:
            (wid,) = params
            rows = []
            for (w, uid), m in self.db.members.items():
                if w == wid and uid in self.db.users:
                    u = self.db.users[uid]
                    rows.append({
                        "user_id": uid,
                        "role": m["role"],
                        "added_at": m["added_at"],
                        "email": u["email"],
                        "full_name": u["full_name"],
                    })
            self._results = rows
            return

        if q.startswith("DELETE FROM workspace_members"):
            wid, uid = params
            if (wid, uid) in self.db.members:
                del self.db.members[(wid, uid)]
                self.rowcount = 1
            return

        if q.startswith("INSERT INTO workspace_analyses"):
            wid, owner_id, aid, name, filename, actor_id = params
            key = (wid, owner_id, aid)
            existing = self.db.analyses.get(key)
            rec = {
                "id": existing["id"] if existing else str(uuid.uuid4()),
                "workspace_id": wid,
                "owner_id": owner_id,
                "analysis_id": aid,
                "name": name,
                "filename": filename,
                "added_by": actor_id,
                "created_at": existing["created_at"] if existing else datetime.now(timezone.utc),
            }
            self.db.analyses[key] = rec
            self._results = [dict(rec)]
            self.rowcount = 1
            return

        if "FROM workspace_analyses wa JOIN users u" in q:
            (wid,) = params
            rows = []
            for (w, _, aid), a in self.db.analyses.items():
                if w == wid:
                    d = dict(a)
                    d["added_by_email"] = self.db.users[a["added_by"]]["email"]
                    d["comment_count"] = sum(
                        1 for c in self.db.comments.values()
                        if c["workspace_id"] == wid and c["analysis_id"] == aid
                    )
                    rows.append(d)
            self._results = rows
            return

        if q.startswith("SELECT ") and "FROM workspace_analyses WHERE workspace_id = %s AND analysis_id = %s" in q:
            wid, aid = params
            for (w, _, a_id), a in self.db.analyses.items():
                if w == wid and a_id == aid:
                    self._results = [dict(a)]
                    return
            return

        if q.startswith("UPDATE workspace_analyses SET name = %s"):
            new_name, wid, aid = params
            for (w, _, a_id), a in self.db.analyses.items():
                if w == wid and a_id == aid:
                    a["name"] = new_name
                    self.rowcount += 1
            return

        if q.startswith("DELETE FROM workspace_analyses"):
            wid, aid = params
            before = len(self.db.analyses)
            self.db.analyses = {k: v for k, v in self.db.analyses.items() if not (k[0] == wid and k[2] == aid)}
            self.rowcount = before - len(self.db.analyses)
            return

        if "FROM analysis_comments WHERE workspace_id = %s AND analysis_id = %s" in q:
            wid, aid = params
            self._results = [
                dict(c) for c in self.db.comments.values()
                if c["workspace_id"] == wid and c["analysis_id"] == aid
            ]
            return

        if q.startswith("INSERT INTO analysis_comments"):
            wid, aid, uid, email, body = params
            cid = str(uuid.uuid4())
            rec = {
                "id": cid,
                "workspace_id": wid,
                "analysis_id": aid,
                "user_id": uid,
                "author_email": email,
                "body": body,
                "created_at": datetime.now(timezone.utc),
            }
            self.db.comments[cid] = rec
            self._results = [dict(rec)]
            self.rowcount = 1
            return

        if q.startswith("SELECT user_id FROM analysis_comments"):
            cid, wid = params
            c = self.db.comments.get(cid)
            if c and c["workspace_id"] == wid:
                self._results = [{"user_id": c["user_id"]}]
            return

        if q.startswith("DELETE FROM analysis_comments"):
            cid, wid = params
            c = self.db.comments.get(cid)
            if c and c["workspace_id"] == wid:
                del self.db.comments[cid]
                self.rowcount = 1
            return

        raise NotImplementedError(f"Unhandled SQL in FakeCursor: {q}")

    def fetchone(self):
        return self._results[0] if self._results else None

    def fetchall(self):
        return list(self._results)


def test_role_permission_helpers():
    assert normalize_role("Viewer") == "viewer"
    assert normalize_role("EDITOR") == "editor"
    assert normalize_role("admin") is None

    assert can_view("viewer") and can_view("editor") and can_view("owner")
    assert not can_view(None)

    assert can_comment("viewer") and can_comment("editor") and can_comment("owner")
    assert not can_comment(None)

    assert not can_edit("viewer")
    assert can_edit("editor") and can_edit("owner")

    assert not can_manage_members("viewer")
    assert not can_manage_members("editor")
    assert can_manage_members("owner")

    assert has_permission("owner", "viewer")
    assert not has_permission("viewer", "editor")


def test_workspace_permissions_and_comments_workflow():
    db = FakeDB()
    owner_id = db.add_user("owner@example.com", "Owner")
    editor_id = db.add_user("editor@example.com", "Editor")
    viewer_id = db.add_user("viewer@example.com", "Viewer")
    outsider_id = db.add_user("outsider@example.com", "Outsider")

    svc = WorkspaceService(db.connect)

    # Owner creates workspace
    ws = svc.create_workspace(owner_id, "Q4 Revenue", "Team analysis")
    wid = ws["id"]
    assert ws["role"] == "owner"

    # Owner adds editor and viewer
    svc.add_or_update_member(wid, owner_id, "editor@example.com", "editor")
    svc.add_or_update_member(wid, owner_id, "viewer@example.com", "viewer")
    assert len(svc.list_members(wid, viewer_id)) == 3

    # Outsider cannot view workspace or members
    assert svc.get_workspace_for_user(wid, outsider_id) is None
    with pytest.raises(WorkspacePermissionError):
        svc.list_members(wid, outsider_id)

    # Editor and viewer cannot manage members or delete workspace
    with pytest.raises(WorkspacePermissionError):
        svc.add_or_update_member(wid, editor_id, "outsider@example.com", "viewer")
    with pytest.raises(WorkspacePermissionError):
        svc.remove_member(wid, editor_id, viewer_id)
    with pytest.raises(WorkspacePermissionError):
        svc.delete_workspace(wid, editor_id)

    # Editor adds analysis; viewer cannot add, rename, or remove
    svc.add_analysis_to_workspace(wid, editor_id, editor_id, "ana-1", "Sales Snapshot", "sales.csv")
    with pytest.raises(WorkspacePermissionError):
        svc.add_analysis_to_workspace(wid, viewer_id, viewer_id, "ana-2", "Unauthorized", "x.csv")
    with pytest.raises(WorkspacePermissionError):
        svc.update_workspace_analysis_name(wid, viewer_id, "ana-1", "Hijacked")
    with pytest.raises(WorkspacePermissionError):
        svc.remove_analysis_from_workspace(wid, viewer_id, "ana-1")

    # Editor can rename
    assert svc.update_workspace_analysis_name(wid, editor_id, "ana-1", "Sales Q4 Final") is True

    # Viewer and editor can comment
    c1 = svc.add_comment(wid, viewer_id, "viewer@example.com", "ana-1", "Looks great!")
    c2 = svc.add_comment(wid, editor_id, "editor@example.com", "ana-1", "Updated filters.")
    assert len(svc.list_comments(wid, viewer_id, "ana-1")) == 2

    # Viewer cannot delete editor's comment, but can delete their own
    with pytest.raises(WorkspacePermissionError):
        svc.delete_comment(wid, viewer_id, c2["id"])
    assert svc.delete_comment(wid, viewer_id, c1["id"]) is True

    # Editor can delete any remaining comment and remove analysis
    assert svc.delete_comment(wid, editor_id, c2["id"]) is True
    assert svc.remove_analysis_from_workspace(wid, editor_id, "ana-1") is True

    # Owner can delete workspace
    assert svc.delete_workspace(wid, owner_id) is True
    assert svc.list_workspaces_for_user(owner_id) == []


def test_workspace_routes_auth_and_permissions(monkeypatch):
    db = FakeDB()
    owner_id = db.add_user("owner@example.com", "Owner")
    viewer_id = db.add_user("viewer@example.com", "Viewer")
    svc = WorkspaceService(db.connect)
    ws = svc.create_workspace(owner_id, "Shared Team")
    svc.add_or_update_member(ws["id"], owner_id, "viewer@example.com", "viewer")
    svc.add_analysis_to_workspace(ws["id"], owner_id, owner_id, "a1", "Report 1", "r1.csv")

    monkeypatch.setattr(clearlytics_app, "workspace_service", svc)
    client = clearlytics_app.app.test_client()

    # Unauthenticated redirects to login
    resp = client.get("/workspaces")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]

    # Viewer logs in
    with client.session_transaction() as sess:
        sess["user"] = viewer_id
        sess["email"] = "viewer@example.com"

    assert client.get("/workspaces").status_code == 200
    assert client.get(f"/workspaces/{ws['id']}").status_code == 200
    assert client.get(f"/workspaces/{ws['id']}/analyses/a1").status_code == 200

    # Viewer can post comment
    resp_comment = client.post(
        f"/workspaces/{ws['id']}/analyses/a1/comments",
        data={"body": "Viewer feedback"},
        follow_redirects=True,
    )
    assert resp_comment.status_code == 200
    assert b"Viewer feedback" in resp_comment.data

    # Viewer cannot rename analysis
    resp_rename = client.post(
        f"/workspaces/{ws['id']}/analyses/a1/rename",
        data={"name": "Viewer Hacked"},
        follow_redirects=True,
    )
    assert resp_rename.status_code == 200
    assert b"Editor or owner permission required" in resp_rename.data


def test_auto_creates_missing_workspace_tables():
    db = FakeDB(schema_ready=False)
    owner_id = db.add_user("owner@example.com", "Owner")
    svc = WorkspaceService(db.connect)

    # First call detects missing tables and runs DDL automatically
    assert svc.list_workspaces_for_user(owner_id) == []
    assert db.schema_ready is True
    assert db.schema_ddl_runs == 1

    # Subsequent calls do not re-run DDL
    svc.create_workspace(owner_id, "Team Alpha")
    assert db.schema_ddl_runs == 1
