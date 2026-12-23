"""Collaboration service: workspaces, viewer/editor/owner permissions, and comments."""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

VALID_ROLES = ("viewer", "editor", "owner")
ASSIGNABLE_ROLES = ("viewer", "editor")
ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3}


class WorkspacePermissionError(PermissionError):
    """Raised when a user lacks the required workspace role."""


def normalize_role(role: Optional[str]) -> Optional[str]:
    if not role:
        return None
    cleaned = str(role).strip().lower()
    return cleaned if cleaned in ROLE_RANK else None


def has_permission(role: Optional[str], required_role: str) -> bool:
    r = normalize_role(role)
    req = normalize_role(required_role)
    if not r or not req:
        return False
    return ROLE_RANK[r] >= ROLE_RANK[req]


def can_view(role: Optional[str]) -> bool:
    return has_permission(role, "viewer")


def can_comment(role: Optional[str]) -> bool:
    return has_permission(role, "viewer")


def can_edit(role: Optional[str]) -> bool:
    return has_permission(role, "editor")


def can_manage_members(role: Optional[str]) -> bool:
    return has_permission(role, "owner")


class WorkspaceService:
    """PostgreSQL-backed workspace, member-permission, and comment operations."""

    _SCHEMA_CHECK_SQL = """
        SELECT
            to_regclass('public.workspaces') IS NOT NULL
            AND to_regclass('public.workspace_members') IS NOT NULL
            AND to_regclass('public.workspace_analyses') IS NOT NULL
            AND to_regclass('public.analysis_comments') IS NOT NULL AS ready
    """

    _SCHEMA_DDL_SQL = """
        CREATE OR REPLACE FUNCTION public.set_updated_at()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $$;

        CREATE TABLE IF NOT EXISTS public.workspaces (
            id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            name        TEXT        NOT NULL,
            description TEXT        NOT NULL DEFAULT '',
            owner_id    UUID        NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_trigger WHERE tgname = 'trg_workspaces_updated_at'
            ) THEN
                CREATE TRIGGER trg_workspaces_updated_at
                    BEFORE UPDATE ON public.workspaces
                    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();
            END IF;
        END;
        $$;

        CREATE TABLE IF NOT EXISTS public.workspace_members (
            workspace_id UUID        NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
            user_id      UUID        NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            role         TEXT        NOT NULL CHECK (role IN ('owner', 'editor', 'viewer')),
            added_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS public.workspace_analyses (
            id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  UUID        NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
            owner_id      UUID        NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            analysis_id   TEXT        NOT NULL,
            name          TEXT        NOT NULL,
            filename      TEXT        NOT NULL,
            added_by      UUID        NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, owner_id, analysis_id)
        );

        CREATE TABLE IF NOT EXISTS public.analysis_comments (
            id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  UUID        NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
            analysis_id   TEXT        NOT NULL,
            user_id       UUID        NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            author_email  TEXT        NOT NULL,
            body          TEXT        NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE INDEX IF NOT EXISTS idx_workspace_members_user ON public.workspace_members(user_id);
        CREATE INDEX IF NOT EXISTS idx_workspace_analyses_ws ON public.workspace_analyses(workspace_id);
        CREATE INDEX IF NOT EXISTS idx_analysis_comments_lookup ON public.analysis_comments(workspace_id, analysis_id, created_at);
    """

    def __init__(self, get_db_fn: Callable[[], Any]):
        self._get_db = get_db_fn
        self._schema_lock = threading.Lock()
        self._schema_ready = False

    def ensure_schema(self, conn: Optional[Any] = None) -> None:
        """Create collaboration tables/indexes if an existing DB lacks them."""
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            owns_conn = conn is None
            db_conn = self._get_db() if owns_conn else conn
            try:
                with db_conn.cursor() as cur:
                    cur.execute(self._SCHEMA_CHECK_SQL)
                    row = cur.fetchone()
                    ready = bool(row["ready"] if isinstance(row, dict) else row[0]) if row else False
                    if not ready:
                        cur.execute(self._SCHEMA_DDL_SQL)
                db_conn.commit()
                self._schema_ready = True
            except Exception:
                db_conn.rollback()
                raise
            finally:
                if owns_conn:
                    db_conn.close()

    def _connect(self) -> Any:
        conn = self._get_db()
        if not self._schema_ready:
            try:
                self.ensure_schema(conn)
            except Exception:
                conn.close()
                raise
        return conn

    def _get_role(self, cur: Any, workspace_id: str, user_id: str) -> Optional[str]:
        cur.execute(
            "SELECT role FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
            (str(workspace_id), str(user_id)),
        )
        row = cur.fetchone()
        return row["role"] if row else None

    def create_workspace(self, owner_id: str, name: str, description: str = "") -> Dict[str, Any]:
        cleaned_name = (name or "").strip()
        if not cleaned_name:
            raise ValueError("Workspace name is required.")
        if len(cleaned_name) > 120:
            raise ValueError("Workspace name must be 120 characters or fewer.")
        cleaned_desc = (description or "").strip()[:500]

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO workspaces (name, description, owner_id)
                    VALUES (%s, %s, %s)
                    RETURNING id, name, description, owner_id, created_at, updated_at
                    """,
                    (cleaned_name, cleaned_desc, str(owner_id)),
                )
                ws = dict(cur.fetchone())
                cur.execute(
                    """
                    INSERT INTO workspace_members (workspace_id, user_id, role)
                    VALUES (%s, %s, 'owner')
                    """,
                    (str(ws["id"]), str(owner_id)),
                )
            conn.commit()
            ws["id"] = str(ws["id"])
            ws["owner_id"] = str(ws["owner_id"])
            ws["role"] = "owner"
            return ws
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_workspaces_for_user(self, user_id: str) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        w.id,
                        w.name,
                        w.description,
                        w.owner_id,
                        w.created_at,
                        w.updated_at,
                        wm.role,
                        (SELECT COUNT(*) FROM workspace_members m WHERE m.workspace_id = w.id) AS member_count,
                        (SELECT COUNT(*) FROM workspace_analyses a WHERE a.workspace_id = w.id) AS analysis_count
                    FROM workspaces w
                    JOIN workspace_members wm ON wm.workspace_id = w.id
                    WHERE wm.user_id = %s
                    ORDER BY w.updated_at DESC, w.created_at DESC
                    """,
                    (str(user_id),),
                )
                rows = []
                for r in cur.fetchall():
                    d = dict(r)
                    d["id"] = str(d["id"])
                    d["owner_id"] = str(d["owner_id"])
                    rows.append(d)
                return rows
        finally:
            conn.close()

    def get_workspace_for_user(self, workspace_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT w.id, w.name, w.description, w.owner_id, w.created_at, w.updated_at, wm.role
                    FROM workspaces w
                    JOIN workspace_members wm ON wm.workspace_id = w.id
                    WHERE w.id = %s AND wm.user_id = %s
                    """,
                    (str(workspace_id), str(user_id)),
                )
                row = cur.fetchone()
                if not row:
                    return None
                d = dict(row)
                d["id"] = str(d["id"])
                d["owner_id"] = str(d["owner_id"])
                return d
        finally:
            conn.close()

    def delete_workspace(self, workspace_id: str, actor_id: str) -> bool:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_manage_members(role):
                    raise WorkspacePermissionError("Only workspace owners can delete a workspace.")
                cur.execute("DELETE FROM workspaces WHERE id = %s", (str(workspace_id),))
                deleted = cur.rowcount > 0
            conn.commit()
            return deleted
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_members(self, workspace_id: str, actor_id: str) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_view(role):
                    raise WorkspacePermissionError("You do not have access to this workspace.")
                cur.execute(
                    """
                    SELECT wm.user_id, wm.role, wm.added_at, u.email, u.full_name
                    FROM workspace_members wm
                    JOIN users u ON u.id = wm.user_id
                    WHERE wm.workspace_id = %s
                    ORDER BY
                        CASE wm.role WHEN 'owner' THEN 1 WHEN 'editor' THEN 2 ELSE 3 END,
                        u.email ASC
                    """,
                    (str(workspace_id),),
                )
                rows = []
                for r in cur.fetchall():
                    d = dict(r)
                    d["user_id"] = str(d["user_id"])
                    rows.append(d)
                return rows
        finally:
            conn.close()

    def add_or_update_member(
        self, workspace_id: str, actor_id: str, member_email: str, role: str
    ) -> Dict[str, Any]:
        target_role = normalize_role(role)
        if target_role not in ASSIGNABLE_ROLES:
            raise ValueError("Role must be 'viewer' or 'editor'.")
        email = (member_email or "").strip().lower()
        if not email:
            raise ValueError("Member email is required.")

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                actor_role = self._get_role(cur, workspace_id, actor_id)
                if not can_manage_members(actor_role):
                    raise WorkspacePermissionError("Only workspace owners can manage members.")

                cur.execute("SELECT id, email, full_name FROM users WHERE email = %s", (email,))
                user = cur.fetchone()
                if not user:
                    raise ValueError(f"No Clearlytics account found for '{email}'.")

                target_uid = str(user["id"])
                existing_role = self._get_role(cur, workspace_id, target_uid)
                if existing_role == "owner":
                    raise ValueError("Cannot change the workspace owner's role.")

                cur.execute(
                    """
                    INSERT INTO workspace_members (workspace_id, user_id, role)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (workspace_id, user_id)
                    DO UPDATE SET role = EXCLUDED.role
                    """,
                    (str(workspace_id), target_uid, target_role),
                )
            conn.commit()
            return {
                "user_id": target_uid,
                "email": user["email"],
                "full_name": user.get("full_name"),
                "role": target_role,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def remove_member(self, workspace_id: str, actor_id: str, target_user_id: str) -> bool:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                actor_role = self._get_role(cur, workspace_id, actor_id)
                if not can_manage_members(actor_role):
                    raise WorkspacePermissionError("Only workspace owners can remove members.")

                target_role = self._get_role(cur, workspace_id, target_user_id)
                if target_role == "owner":
                    raise ValueError("Cannot remove the workspace owner.")

                cur.execute(
                    "DELETE FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
                    (str(workspace_id), str(target_user_id)),
                )
                removed = cur.rowcount > 0
            conn.commit()
            return removed
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_workspace_analyses(self, workspace_id: str, actor_id: str) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_view(role):
                    raise WorkspacePermissionError("You do not have access to this workspace.")
                cur.execute(
                    """
                    SELECT
                        wa.id, wa.workspace_id, wa.owner_id, wa.analysis_id,
                        wa.name, wa.filename, wa.added_by, wa.created_at,
                        u.email AS added_by_email,
                        (
                            SELECT COUNT(*) FROM analysis_comments c
                            WHERE c.workspace_id = wa.workspace_id AND c.analysis_id = wa.analysis_id
                        ) AS comment_count
                    FROM workspace_analyses wa
                    JOIN users u ON u.id = wa.added_by
                    WHERE wa.workspace_id = %s
                    ORDER BY wa.created_at DESC
                    """,
                    (str(workspace_id),),
                )
                rows = []
                for r in cur.fetchall():
                    d = dict(r)
                    d["id"] = str(d["id"])
                    d["workspace_id"] = str(d["workspace_id"])
                    d["owner_id"] = str(d["owner_id"])
                    d["added_by"] = str(d["added_by"])
                    rows.append(d)
                return rows
        finally:
            conn.close()

    def add_analysis_to_workspace(
        self,
        workspace_id: str,
        actor_id: str,
        owner_id: str,
        analysis_id: str,
        name: str,
        filename: str,
    ) -> Dict[str, Any]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_edit(role):
                    raise WorkspacePermissionError("Editor or owner permission required to add analyses.")

                cur.execute(
                    """
                    INSERT INTO workspace_analyses (workspace_id, owner_id, analysis_id, name, filename, added_by)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (workspace_id, owner_id, analysis_id)
                    DO UPDATE SET name = EXCLUDED.name, filename = EXCLUDED.filename
                    RETURNING id, workspace_id, owner_id, analysis_id, name, filename, added_by, created_at
                    """,
                    (str(workspace_id), str(owner_id), str(analysis_id), name, filename, str(actor_id)),
                )
                rec = dict(cur.fetchone())
            conn.commit()
            rec["id"] = str(rec["id"])
            rec["workspace_id"] = str(rec["workspace_id"])
            rec["owner_id"] = str(rec["owner_id"])
            rec["added_by"] = str(rec["added_by"])
            return rec
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_workspace_analysis(
        self, workspace_id: str, actor_id: str, analysis_id: str
    ) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_view(role):
                    raise WorkspacePermissionError("You do not have access to this workspace.")
                cur.execute(
                    """
                    SELECT id, workspace_id, owner_id, analysis_id, name, filename, added_by, created_at
                    FROM workspace_analyses
                    WHERE workspace_id = %s AND analysis_id = %s
                    """,
                    (str(workspace_id), str(analysis_id)),
                )
                row = cur.fetchone()
                if not row:
                    return None
                d = dict(row)
                d["id"] = str(d["id"])
                d["workspace_id"] = str(d["workspace_id"])
                d["owner_id"] = str(d["owner_id"])
                d["added_by"] = str(d["added_by"])
                return d
        finally:
            conn.close()

    def update_workspace_analysis_name(
        self, workspace_id: str, actor_id: str, analysis_id: str, new_name: str
    ) -> bool:
        cleaned = (new_name or "").strip()
        if not cleaned:
            raise ValueError("Analysis name cannot be empty.")
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_edit(role):
                    raise WorkspacePermissionError("Editor or owner permission required to rename analyses.")
                cur.execute(
                    """
                    UPDATE workspace_analyses
                    SET name = %s
                    WHERE workspace_id = %s AND analysis_id = %s
                    """,
                    (cleaned, str(workspace_id), str(analysis_id)),
                )
                updated = cur.rowcount > 0
            conn.commit()
            return updated
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def remove_analysis_from_workspace(
        self, workspace_id: str, actor_id: str, analysis_id: str
    ) -> bool:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_edit(role):
                    raise WorkspacePermissionError("Editor or owner permission required to remove analyses.")
                cur.execute(
                    "DELETE FROM workspace_analyses WHERE workspace_id = %s AND analysis_id = %s",
                    (str(workspace_id), str(analysis_id)),
                )
                removed = cur.rowcount > 0
            conn.commit()
            return removed
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_comments(
        self, workspace_id: str, actor_id: str, analysis_id: str
    ) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_view(role):
                    raise WorkspacePermissionError("You do not have access to this workspace.")
                cur.execute(
                    """
                    SELECT id, workspace_id, analysis_id, user_id, author_email, body, created_at
                    FROM analysis_comments
                    WHERE workspace_id = %s AND analysis_id = %s
                    ORDER BY created_at ASC
                    """,
                    (str(workspace_id), str(analysis_id)),
                )
                rows = []
                for r in cur.fetchall():
                    d = dict(r)
                    d["id"] = str(d["id"])
                    d["workspace_id"] = str(d["workspace_id"])
                    d["user_id"] = str(d["user_id"])
                    rows.append(d)
                return rows
        finally:
            conn.close()

    def add_comment(
        self,
        workspace_id: str,
        actor_id: str,
        author_email: str,
        analysis_id: str,
        body: str,
    ) -> Dict[str, Any]:
        cleaned = (body or "").strip()
        if not cleaned:
            raise ValueError("Comment cannot be empty.")
        if len(cleaned) > 2000:
            raise ValueError("Comment must be 2000 characters or fewer.")

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_comment(role):
                    raise WorkspacePermissionError("You do not have permission to comment in this workspace.")

                cur.execute(
                    """
                    INSERT INTO analysis_comments (workspace_id, analysis_id, user_id, author_email, body)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id, workspace_id, analysis_id, user_id, author_email, body, created_at
                    """,
                    (str(workspace_id), str(analysis_id), str(actor_id), author_email, cleaned),
                )
                comment = dict(cur.fetchone())
            conn.commit()
            comment["id"] = str(comment["id"])
            comment["workspace_id"] = str(comment["workspace_id"])
            comment["user_id"] = str(comment["user_id"])
            return comment
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def delete_comment(self, workspace_id: str, actor_id: str, comment_id: str) -> bool:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                role = self._get_role(cur, workspace_id, actor_id)
                if not can_view(role):
                    raise WorkspacePermissionError("You do not have access to this workspace.")

                cur.execute(
                    "SELECT user_id FROM analysis_comments WHERE id = %s AND workspace_id = %s",
                    (str(comment_id), str(workspace_id)),
                )
                row = cur.fetchone()
                if not row:
                    return False
                if str(row["user_id"]) != str(actor_id) and not can_edit(role):
                    raise WorkspacePermissionError("Only the comment author, an editor, or an owner can delete this comment.")

                cur.execute(
                    "DELETE FROM analysis_comments WHERE id = %s AND workspace_id = %s",
                    (str(comment_id), str(workspace_id)),
                )
                deleted = cur.rowcount > 0
            conn.commit()
            return deleted
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
