-- 图片管理站登录 / 用户管理 / 操作审计（PostgreSQL 10+）
-- 由数据库管理员手动执行；不会创建默认账号，也不会改动图片或图片版本表。
-- 已有同名对象时直接失败并回滚，请勿用 IF NOT EXISTS 隐藏结构不兼容问题。

BEGIN;

CREATE TABLE public.image_manager_users (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username       varchar(64) NOT NULL UNIQUE,
    display_name   varchar(100) NOT NULL,
    password_hash  text NOT NULL,
    role           varchar(10) NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user', 'readonly')),
    permissions    jsonb NOT NULL DEFAULT '[]'::jsonb,
    status         varchar(10) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'frozen', 'deleted')),
    created_at     timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at     timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_login_at  timestamptz,
    CONSTRAINT ck_image_manager_username CHECK (username ~ '^[a-z0-9_.-]{3,64}$'),
    CONSTRAINT ck_image_manager_display_name CHECK (btrim(display_name) <> ''),
    CONSTRAINT ck_image_manager_password_hash CHECK (password_hash LIKE 'scrypt:%')
);

CREATE TABLE public.image_manager_sessions (
    token_hash  char(64) PRIMARY KEY CHECK (token_hash ~ '^[a-f0-9]{64}$'),
    user_id     bigint NOT NULL REFERENCES public.image_manager_users(id),
    created_at  timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at  timestamptz NOT NULL,
    CONSTRAINT ck_image_manager_session_expiry CHECK (expires_at > created_at)
);
CREATE INDEX idx_image_manager_sessions_user ON public.image_manager_sessions(user_id);
CREATE INDEX idx_image_manager_sessions_expiry ON public.image_manager_sessions(expires_at);

CREATE TABLE public.image_manager_audit_log (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_user_id   bigint REFERENCES public.image_manager_users(id),
    actor_username  varchar(64) NOT NULL DEFAULT '',
    action          varchar(80) NOT NULL,
    outcome         varchar(10) NOT NULL CHECK (outcome IN ('success', 'failure', 'denied')),
    source          varchar(10) NOT NULL DEFAULT 'server' CHECK (source IN ('server', 'client')),
    target_type     varchar(50) NOT NULL DEFAULT '',
    target_id       varchar(160) NOT NULL DEFAULT '',
    details         jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(details) = 'object'),
    client_ip       inet,
    user_agent      varchar(500) NOT NULL DEFAULT '',
    request_method  varchar(10) NOT NULL DEFAULT '',
    request_path    varchar(300) NOT NULL DEFAULT '',
    created_at      timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_image_manager_audit_actor ON public.image_manager_audit_log(actor_username, id DESC);
CREATE INDEX idx_image_manager_audit_action ON public.image_manager_audit_log(action, id DESC);
CREATE INDEX idx_image_manager_login_failures_user ON public.image_manager_audit_log(actor_username, created_at)
    WHERE action = 'auth.login_failure';
CREATE INDEX idx_image_manager_login_failures_ip ON public.image_manager_audit_log(client_ip, created_at)
    WHERE action = 'auth.login_failure';

COMMENT ON TABLE public.image_manager_users IS '图片管理账号；删除使用 deleted 软删除以保留日志归属，用户名永不复用';
COMMENT ON COLUMN public.image_manager_users.password_hash IS 'Werkzeug scrypt 密码散列；禁止保存明文密码';
COMMENT ON TABLE public.image_manager_sessions IS '固定有效期 8 小时；仅保存会话随机令牌的 SHA-256 散列';
COMMENT ON TABLE public.image_manager_audit_log IS '登录、账号管理、图片查询和页面操作记录；应用账号应只有 SELECT / INSERT 权限';
COMMENT ON COLUMN public.image_manager_audit_log.source IS 'server 是服务端执行记录；client 是登录用户浏览器上报的本地版本操作，不代表版本已经保存到数据库';
COMMENT ON COLUMN public.image_manager_audit_log.actor_username IS '操作人用户名快照；登录失败时为尝试的用户名';

COMMIT;

-- 使用专用非超级用户运行应用；不要直接把数据库所有者密码放到公网服务里。
-- 以下仅是授权模板，请把 image_manager_app 换成由您创建的专用角色：
-- GRANT USAGE ON SCHEMA public TO image_manager_app;
-- GRANT SELECT ON public.ods_fbm_image_upload TO image_manager_app;
-- GRANT SELECT, INSERT, UPDATE ON public.image_manager_users TO image_manager_app;
-- GRANT SELECT, INSERT, DELETE ON public.image_manager_sessions TO image_manager_app;
-- GRANT UPDATE (expires_at) ON public.image_manager_sessions TO image_manager_app; -- 会话行锁所需
-- GRANT SELECT, INSERT ON public.image_manager_audit_log TO image_manager_app;
-- GRANT USAGE, SELECT ON SEQUENCE public.image_manager_users_id_seq TO image_manager_app;
-- GRANT USAGE, SELECT ON SEQUENCE public.image_manager_audit_log_id_seq TO image_manager_app;
-- 不给应用角色审计表 UPDATE / DELETE 权限，账号表也不需要 DELETE 权限。
-- 日志保留周期、备份及过期会话清理由数据库管理员另行安排，不由站点自动删除。
