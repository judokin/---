"""图片管理站的 PostgreSQL 账号、会话和审计存储；不会自动建表。"""

from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import date, datetime
import hashlib
import ipaddress
import re
import secrets
from pathlib import Path

import psycopg2
from psycopg2.extras import Json, RealDictCursor
from werkzeug.security import check_password_hash, generate_password_hash

import pg_set_excel_by_skc_size as matcher


USERNAME_PATTERN = re.compile(r"[a-z0-9_.-]{3,64}\Z")
DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_urlsafe(32), method="scrypt")
SAFE_USER_COLUMNS = "id, username, display_name, role, status, created_at, updated_at, last_login_at, permissions"
DETAIL_KEYS = frozenset({
    "username", "display_name", "role", "status", "previous_status", "reason", "permissions", "source_id", "match_msku", "store_name", "platform_name", "match_status",
    "platform", "material", "material_direction", "version_id", "version_name",
    "previous_name", "name", "group", "size", "from_slot", "to_slot", "from", "to",
    "skc", "query", "q", "http_status", "description", "count", "enabled", "page", "filename", "group_index", "slot",
})


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def normalize_username(value: str) -> str:
    if not isinstance(value, str):
        raise AuthError("用户名格式不正确。")
    value = value.strip().lower()
    if not USERNAME_PATTERN.fullmatch(value):
        raise AuthError("用户名需要 3–64 位，只能包含英文字母、数字、下划线、点和短横线。")
    return value


def validate_password(value: str) -> None:
    if not isinstance(value, str) or not 12 <= len(value) <= 128:
        raise AuthError("密码长度必须为 12–128 个字符。")


def safe_user(row: dict) -> dict:
    return {
        key: value.isoformat() if isinstance(value, (datetime, date)) else value
        for key, value in dict(row).items()
        if key in SAFE_USER_COLUMNS.split(", ")
    }


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _lock_key(value: str) -> int:
    return int.from_bytes(hashlib.sha256(value.encode("utf-8")).digest()[:8], "big", signed=True)


def _safe_details(details: dict | None) -> dict:
    if not isinstance(details, dict):
        return {}
    result = {}
    for key, value in details.items():
        if key not in DETAIL_KEYS:
            continue
        if isinstance(value, str):
            # 日志不保存签名图片地址、密码或其他任意结构的原始请求数据。
            value = re.sub(r"https?://\S+", "[URL omitted]", value[:500], flags=re.I)
            result[key] = value
        elif value is None or isinstance(value, (bool, int, float)):
            result[key] = value
    return result


class AuthStore:
    def __init__(self, config_path: Path):
        self.config_path = Path(config_path)

    @contextmanager
    def _transaction(self):
        config = matcher.load_pg_config(self.config_path)
        with closing(psycopg2.connect(**config)) as connection:
            with connection:
                with connection.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '15s'")
                    cursor.execute("SET LOCAL lock_timeout = '10s'")
                    yield cursor

    @staticmethod
    def _admin_lock(cursor):
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_lock_key("image-manager-admin-mutations"),))

    @staticmethod
    def _context(context: dict) -> tuple:
        context = context or {}
        try:
            address = str(ipaddress.ip_address(context.get("ip", "")))
        except ValueError:
            address = None
        return (
            address, str(context.get("user_agent", ""))[:500],
            str(context.get("method", ""))[:10], str(context.get("path", "")).split("?", 1)[0][:300],
        )

    @classmethod
    def _audit(cls, cursor, actor, action, context, details=None, source="server",
               outcome="success", target_type="", target_id=""):
        if source not in {"server", "client"} or outcome not in {"success", "failure", "denied"}:
            raise AuthError("日志参数不正确。")
        if not isinstance(action, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{1,79}", action):
            raise AuthError("日志操作类型不正确。")
        actor = actor or {}
        cursor.execute("""
            INSERT INTO public.image_manager_audit_log
                (actor_user_id, actor_username, action, outcome, source, target_type,
                 target_id, details, client_ip, user_agent, request_method, request_path)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            actor.get("id"), str(actor.get("username", ""))[:64], action, outcome, source,
            str(target_type)[:50], str(target_id)[:160], Json(_safe_details(details)),
            *cls._context(context),
        ))

    @staticmethod
    def _actor(cursor, actor_id):
        cursor.execute(f"SELECT {SAFE_USER_COLUMNS} FROM public.image_manager_users WHERE id = %s FOR UPDATE", (actor_id,))
        actor = cursor.fetchone()
        if not actor or actor["role"] != "admin" or actor["status"] != "active":
            raise AuthError("只有正常状态的管理员可以执行此操作。", 403)
        return actor

    def bootstrap_admin(self, username, password, display_name=""):
        username = normalize_username(username)
        validate_password(password)
        display_name = self._display_name(display_name, username)
        password_hash = generate_password_hash(password, method="scrypt")
        with self._transaction() as cursor:
            self._admin_lock(cursor)
            cursor.execute("SELECT id FROM public.image_manager_users LIMIT 1")
            if cursor.fetchone():
                raise AuthError("账号表已经有用户，不能重复初始化管理员；请通过已有管理员添加账号。", 409)
            cursor.execute(f"""
                INSERT INTO public.image_manager_users (username, display_name, password_hash, role)
                VALUES (%s, %s, %s, 'admin') RETURNING {SAFE_USER_COLUMNS}
            """, (username, display_name, password_hash))
            user = safe_user(cursor.fetchone())
            self._audit(cursor, user, "admin.bootstrap", {"method": "CLI", "path": "bootstrap-admin"},
                        {"username": username, "role": "admin"}, target_type="user", target_id=user["id"])
            return user

    @staticmethod
    def _display_name(value, username):
        if not isinstance(value, str) or len(value.strip()) > 100:
            raise AuthError("显示名称不能超过 100 个字符。")
        return value.strip() or username

    def login(self, username, password, context):
        # 登录时统一错误提示；非法用户名也执行一次相同成本的密码验证。
        candidate = username.strip().lower()[:64] if isinstance(username, str) else ""
        password_ok = isinstance(password, str) and 12 <= len(password) <= 128
        valid_name = isinstance(username, str) and len(username.strip()) <= 64 and bool(USERNAME_PATTERN.fullmatch(candidate))
        address = self._context(context)[0]
        error = None
        result = None
        with self._transaction() as cursor:
            keys = sorted({_lock_key("login-user:" + candidate), _lock_key("login-ip:" + str(address))})
            for key in keys:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", (key,))
            cursor.execute("""
                SELECT count(*) FILTER (WHERE actor_username = %s) AS user_failures,
                       count(*) FILTER (WHERE client_ip = %s::inet) AS ip_failures
                FROM public.image_manager_audit_log
                WHERE action = 'auth.login_failure' AND created_at > NOW() - INTERVAL '15 minutes'
                  AND (actor_username = %s OR client_ip = %s::inet)
            """, (candidate, address, candidate, address))
            failures = cursor.fetchone()
            if failures["user_failures"] >= 5 or failures["ip_failures"] >= 20:
                self._audit(cursor, {"username": candidate}, "auth.login_throttled", context, outcome="denied")
                error = AuthError("登录尝试过于频繁，请在 15 分钟后重试。", 429)
            else:
                cursor.execute("SELECT * FROM public.image_manager_users WHERE username = %s FOR UPDATE", (candidate if valid_name else "",))
                row = cursor.fetchone()
                hash_value = row["password_hash"] if row else DUMMY_PASSWORD_HASH
                verified = check_password_hash(hash_value, password if password_ok else "invalid-password")
                if not row or not verified or not password_ok or row["status"] != "active":
                    self._audit(cursor, {"username": candidate}, "auth.login_failure", context, outcome="failure")
                    error = AuthError("用户名或密码错误，或账号已被停用。", 401)
                else:
                    raw_token = secrets.token_urlsafe(48)
                    cursor.execute("DELETE FROM public.image_manager_sessions WHERE user_id = %s AND expires_at <= NOW()", (row["id"],))
                    cursor.execute("""
                        INSERT INTO public.image_manager_sessions (token_hash, user_id, expires_at)
                        VALUES (%s, %s, NOW() + INTERVAL '8 hours')
                    """, (token_hash(raw_token), row["id"]))
                    cursor.execute("UPDATE public.image_manager_users SET last_login_at = NOW() WHERE id = %s", (row["id"],))
                    user = safe_user(row)
                    self._audit(cursor, user, "auth.login", context)
                    result = {"token": raw_token, "user": user}
        # 失败审计必须先提交，不能随业务错误一起回滚。
        if error:
            raise error
        return result

    def get_session(self, token):
        if not isinstance(token, str) or not 32 <= len(token) <= 128:
            return None
        with self._transaction() as cursor:
            cursor.execute("""
                SELECT u.id, u.username, u.display_name, u.role, u.status, u.permissions
                FROM public.image_manager_sessions s JOIN public.image_manager_users u ON u.id = s.user_id
                WHERE s.token_hash = %s AND s.expires_at > NOW() AND u.status = 'active'
            """, (token_hash(token),))
            row = cursor.fetchone()
            return safe_user(row) if row else None

    def logout(self, token, context):
        if not isinstance(token, str):
            return
        with self._transaction() as cursor:
            cursor.execute("""
                DELETE FROM public.image_manager_sessions WHERE token_hash = %s RETURNING user_id
            """, (token_hash(token),))
            row = cursor.fetchone()
            if row:
                cursor.execute(f"SELECT {SAFE_USER_COLUMNS} FROM public.image_manager_users WHERE id = %s", (row["user_id"],))
                self._audit(cursor, cursor.fetchone(), "auth.logout", context)

    def change_password(self, token, current_password, new_password, context):
        validate_password(new_password)
        if not isinstance(token, str):
            raise AuthError("登录已失效，请重新登录。", 401)
        current_password_valid = isinstance(current_password, str) and 12 <= len(current_password) <= 128
        error = None
        with self._transaction() as cursor:
            # 与冻结 / 删除一致：全局锁 -> 用户行锁 -> 会话行锁，避免锁顺序倒置。
            self._admin_lock(cursor)
            cursor.execute("SELECT user_id FROM public.image_manager_sessions WHERE token_hash = %s", (token_hash(token),))
            session_row = cursor.fetchone()
            if not session_row:
                raise AuthError("登录已失效，请重新登录。", 401)
            cursor.execute("SELECT * FROM public.image_manager_users WHERE id = %s FOR UPDATE", (session_row["user_id"],))
            user = cursor.fetchone()
            cursor.execute("""
                SELECT user_id FROM public.image_manager_sessions
                WHERE token_hash = %s AND expires_at > NOW() FOR UPDATE
            """, (token_hash(token),))
            if not cursor.fetchone() or not user or user["status"] != "active":
                raise AuthError("登录已失效，请重新登录。", 401)
            cursor.execute("""
                SELECT count(*) AS count FROM public.image_manager_audit_log
                WHERE actor_username = %s AND action = 'auth.password_change_failure'
                  AND created_at > NOW() - INTERVAL '15 minutes'
            """, (user["username"],))
            if cursor.fetchone()["count"] >= 5:
                self._audit(cursor, user, "auth.password_change_throttled", context,
                            outcome="denied", target_type="user", target_id=user["id"])
                error = AuthError("修改密码尝试过于频繁，请在 15 分钟后重试。", 429)
            elif not current_password_valid or not check_password_hash(user["password_hash"], current_password):
                self._audit(cursor, user, "auth.password_change_failure", context,
                            outcome="failure", target_type="user", target_id=user["id"])
                error = AuthError("原密码不正确。", 400)
            else:
                new_hash = generate_password_hash(new_password, method="scrypt")
                cursor.execute("UPDATE public.image_manager_users SET password_hash = %s, updated_at = NOW() WHERE id = %s", (new_hash, user["id"]))
                cursor.execute("DELETE FROM public.image_manager_sessions WHERE user_id = %s", (user["id"],))
                self._audit(cursor, user, "auth.password_change", context, target_type="user", target_id=user["id"])
        if error:
            raise error

    def list_users(self):
        with self._transaction() as cursor:
            cursor.execute(f"SELECT {SAFE_USER_COLUMNS} FROM public.image_manager_users ORDER BY id")
            return [safe_user(row) for row in cursor.fetchall()]

    def set_permissions(self, actor_id, user_id, permissions, context):
        allowed = {"images.view", "images.edit", "orders.view", "orders.match"}
        if not isinstance(permissions, list) or any(not isinstance(p, str) or p not in allowed for p in permissions):
            raise AuthError("权限选项无效。")
        permissions = sorted(set(permissions))
        if "orders.match" in permissions and "orders.view" not in permissions:
            raise AuthError("人工匹配权限需要同时开启查看权限。")
        if "images.edit" in permissions and "images.view" not in permissions:
            raise AuthError("图片版本编辑权限需要同时开启查看权限。")
        with self._transaction() as cursor:
            self._admin_lock(cursor)
            actor = self._actor(cursor, actor_id)
            cursor.execute("SELECT role, status FROM public.image_manager_users WHERE id = %s FOR UPDATE", (user_id,))
            target = cursor.fetchone()
            if not target or target["status"] == "deleted":
                raise AuthError("用户不存在。", 404)
            if target["role"] == "readonly" and set(permissions) & {"images.edit", "orders.match"}:
                raise AuthError("只读用户不能授予图片编辑或人工匹配权限。")
            cursor.execute(f"UPDATE public.image_manager_users SET permissions = %s, updated_at = NOW() WHERE id = %s RETURNING {SAFE_USER_COLUMNS}", (Json(permissions), user_id))
            user = safe_user(cursor.fetchone())
            self._audit(cursor, actor, "user.permissions", context, {"permissions": ",".join(permissions)}, target_type="user", target_id=user_id)
            return user

    def set_role(self, actor_id, user_id, role, context):
        if role not in {'admin', 'user', 'readonly'}:
            raise AuthError('角色无效。')
        with self._transaction() as cursor:
            self._admin_lock(cursor)
            actor = self._actor(cursor, actor_id)
            if actor_id == user_id:
                raise AuthError('不能修改当前登录管理员的角色。', 409)
            cursor.execute(f'SELECT {SAFE_USER_COLUMNS} FROM public.image_manager_users WHERE id = %s FOR UPDATE', (user_id,))
            user = cursor.fetchone()
            if not user or user['status'] == 'deleted':
                raise AuthError('用户不存在或已删除。', 404)
            if user['role'] == 'admin' and role != 'admin' and user['status'] == 'active':
                cursor.execute("SELECT count(*) AS n FROM public.image_manager_users WHERE role = 'admin' AND status = 'active'")
                if cursor.fetchone()['n'] <= 1:
                    raise AuthError('至少保留一名正常管理员。', 409)
            permissions = user['permissions']
            if role == 'readonly':
                permissions = [p for p in permissions if p not in {'images.edit', 'orders.match'}]
            cursor.execute(f'UPDATE public.image_manager_users SET role=%s, permissions=%s, updated_at=NOW() WHERE id=%s RETURNING {SAFE_USER_COLUMNS}', (role, Json(permissions), user_id))
            result = safe_user(cursor.fetchone())
            cursor.execute('DELETE FROM public.image_manager_sessions WHERE user_id=%s', (user_id,))
            self._audit(cursor, actor, 'user.role_change', context, {'role':role, 'reason':'previous role: '+user['role']}, target_type='user', target_id=user_id)
            return result

    def create_user(self, actor_id, username, password, display_name, role, context):
        username = normalize_username(username)
        validate_password(password)
        display_name = self._display_name(display_name, username)
        if not isinstance(role, str) or role not in {"admin", "user", "readonly"}:
            raise AuthError("用户角色不正确。")
        password_hash = generate_password_hash(password, method="scrypt")
        with self._transaction() as cursor:
            self._admin_lock(cursor)
            actor = self._actor(cursor, actor_id)
            cursor.execute("SELECT id FROM public.image_manager_users WHERE username = %s", (username,))
            if cursor.fetchone():
                raise AuthError("该用户名已存在（已删除的账号也不能复用用户名）。", 409)
            cursor.execute(f"""
                INSERT INTO public.image_manager_users (username, display_name, password_hash, role, permissions)
                VALUES (%s, %s, %s, %s, %s) RETURNING {SAFE_USER_COLUMNS}
            """, (username, display_name, password_hash, role, Json(["images.view"] if role == "readonly" else ["images.view", "images.edit"])))
            user = safe_user(cursor.fetchone())
            self._audit(cursor, actor, "user.create", context, {"username": username, "role": role},
                        target_type="user", target_id=user["id"])
            return user

    def set_user_status(self, actor_id, user_id, status, context):
        if not isinstance(status, str) or status not in {"active", "frozen", "deleted"}:
            raise AuthError("账号状态不正确。")
        with self._transaction() as cursor:
            self._admin_lock(cursor)
            actor = self._actor(cursor, actor_id)
            cursor.execute(f"SELECT {SAFE_USER_COLUMNS} FROM public.image_manager_users WHERE id = %s FOR UPDATE", (user_id,))
            user = cursor.fetchone()
            if not user:
                raise AuthError("用户不存在。", 404)
            if user["status"] == "deleted":
                raise AuthError("账号已删除，不能恢复或修改。", 409)
            if user["id"] == actor["id"] and status != "active":
                raise AuthError("不能冻结或删除当前登录的管理员账号。", 409)
            if user["role"] == "admin" and user["status"] == "active" and status != "active":
                cursor.execute("SELECT count(*) AS count FROM public.image_manager_users WHERE role = 'admin' AND status = 'active'")
                if cursor.fetchone()["count"] <= 1:
                    raise AuthError("至少需要保留一名正常状态的管理员。", 409)
            previous_status = user["status"]
            cursor.execute(f"""
                UPDATE public.image_manager_users SET status = %s, updated_at = NOW()
                WHERE id = %s RETURNING {SAFE_USER_COLUMNS}
            """, (status, user_id))
            updated = safe_user(cursor.fetchone())
            if status in {"frozen", "deleted"}:
                cursor.execute("DELETE FROM public.image_manager_sessions WHERE user_id = %s", (user_id,))
            action = {"active": "user.unfreeze", "frozen": "user.freeze", "deleted": "user.delete"}[status]
            self._audit(cursor, actor, action, context, {
                "username": user["username"], "status": status, "previous_status": previous_status,
            }, target_type="user", target_id=user_id)
            return updated

    def list_audit(self, page=1, username="", action=""):
        page = max(1, min(int(page), 100000))
        page_size = 50
        clauses, params = [], []
        if username:
            clauses.append("actor_username = %s")
            params.append(str(username).strip().lower()[:64])
        if action:
            clauses.append("action = %s")
            params.append(str(action)[:80])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._transaction() as cursor:
            cursor.execute("""SELECT count(DISTINCT actor_user_id) AS active_users,
                (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Shanghai')::date AS activity_date
                FROM public.image_manager_audit_log
                WHERE actor_user_id IS NOT NULL AND outcome = 'success'
                  AND created_at >= (date_trunc('day', CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Shanghai') AT TIME ZONE 'Asia/Shanghai')
                  AND created_at < ((date_trunc('day', CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Shanghai') + interval '1 day') AT TIME ZONE 'Asia/Shanghai')""")
            activity = cursor.fetchone()
            cursor.execute("SELECT count(*) AS total FROM public.image_manager_audit_log" + where, tuple(params))
            total = cursor.fetchone()["total"]
            cursor.execute("""
                SELECT id, actor_user_id, actor_username, action, outcome, source, target_type,
                       target_id, details, client_ip::text AS client_ip, user_agent,
                       request_method, request_path, created_at
                FROM public.image_manager_audit_log
            """ + where + " ORDER BY id DESC LIMIT %s OFFSET %s", (*params, page_size, (page - 1) * page_size))
            items = [{key: value.isoformat() if isinstance(value, (datetime, date)) else value
                      for key, value in dict(row).items()} for row in cursor.fetchall()]
            return {"items": items, "total": total, "page": page, "page_size": page_size,
                    "today_active_users": activity['active_users'], "activity_date": str(activity['activity_date'])}

    def record(self, actor, action, context, details=None, source="server", outcome="success", target_type="", target_id=""):
        with self._transaction() as cursor:
            self._audit(cursor, actor, action, context, details, source, outcome, target_type, target_id)
