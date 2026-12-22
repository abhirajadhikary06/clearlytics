-- =============================================================
-- Clearlytics – Neon (PostgreSQL) Schema
-- Run this once against your Neon database.
-- =============================================================

CREATE TABLE IF NOT EXISTS public.users (
    id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    email         TEXT        NOT NULL UNIQUE,
    full_name     TEXT,
    password_hash TEXT        NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT email_format CHECK (email ~* '^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]+$')
);

-- Keep updated_at current automatically
CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_users_updated_at ON public.users;
CREATE TRIGGER trg_users_updated_at
    BEFORE UPDATE ON public.users
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- =============================================================
-- Collaboration: Workspaces, Members (viewer/editor/owner), Comments
-- =============================================================

CREATE TABLE IF NOT EXISTS public.workspaces (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    name        TEXT        NOT NULL,
    description TEXT        NOT NULL DEFAULT '',
    owner_id    UUID        NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_workspaces_updated_at ON public.workspaces;
CREATE TRIGGER trg_workspaces_updated_at
    BEFORE UPDATE ON public.workspaces
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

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
