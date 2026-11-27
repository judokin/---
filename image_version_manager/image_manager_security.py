"""图片管理站认证边界；业务路由和文件不能绕过这里的会话校验。"""

from datetime import timedelta
import hmac
import ipaddress
import os
import secrets
from urllib.parse import urlsplit

from flask import g, jsonify, redirect, request, send_file, session

try:
    from .image_manager_auth import AuthError, AuthStore
    from .image_manager_versions import VersionStore
except ImportError:  # 兼容直接导入
    from image_manager_auth import AuthError, AuthStore
    from image_manager_versions import VersionStore


CLIENT_ACTIONS = frozenset({
    "version.create", "version.rename", "version.delete", "version.reorder",
    "version.enable", "version.disable", "version.reset", "config.import",
    "config.export", "preview.open", "navigation.change",
})
DETAIL_KEYS = frozenset({
    "platform", "material", "version_id", "version_name", "group", "from_slot",
    "to_slot", "skc", "name", "description",
})
PUBLIC_ENDPOINTS = frozenset({"login_page", "auth_session", "auth_login", "health"})


def json_body():
    if not request.is_json:
        raise AuthError("请使用 JSON 提交请求。", 415)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise AuthError("请求内容必须是 JSON 对象。")
    return body


def init_security(app, root):
    secret = app.config.get("SECRET_KEY") or os.environ.get("IMAGE_MANAGER_SECRET_KEY", "")
    public_origin = app.config["PUBLIC_ORIGIN"]
    public_https = bool(public_origin) and urlsplit(public_origin).scheme == "https"
    # 临时 IP + HTTP 部署必须显式开启；不影响固定密钥、认证或 CSRF 校验。
    allow_insecure_http = app.config.get(
        "ALLOW_INSECURE_HTTP", os.environ.get("IMAGE_MANAGER_ALLOW_INSECURE_HTTP", "")
    ) in (True, "1")
    if public_origin and not public_https and not allow_insecure_http:
        raise ValueError("公网部署必须使用 HTTPS 的 IMAGE_MANAGER_PUBLIC_ORIGIN。")
    if not secret:
        if public_origin:
            raise ValueError("公网部署必须配置至少 32 字符的 IMAGE_MANAGER_SECRET_KEY。")
        secret = secrets.token_hex(32)
        app.logger.warning("未设置固定会话密钥：仅允许本地访问，重启后需重新登录。")
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError("IMAGE_MANAGER_SECRET_KEY 至少需要 32 个字符。")
    if public_origin and not public_https:
        app.logger.warning("已显式启用公网 HTTP：密码和会话不加密传输，请限制访问 IP 并尽快配置 HTTPS。")
    app.config.update(
        SECRET_KEY=secret, SESSION_COOKIE_NAME="image_manager_session",
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=public_https,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        SESSION_REFRESH_EACH_REQUEST=False,
    )
    trusted_proxy_ips = app.config.get("TRUSTED_PROXY_IPS", os.environ.get("IMAGE_MANAGER_TRUSTED_PROXY_IPS", ""))
    if isinstance(trusted_proxy_ips, str):
        trusted_proxy_ips = trusted_proxy_ips.split(",")
    trusted_proxy_ips = {str(ipaddress.ip_address(value.strip())) for value in trusted_proxy_ips if value.strip()}
    store = app.config.get("AUTH_STORE") or AuthStore(app.config["PG_CONFIG_PATH"])
    app.extensions["image_manager_auth"] = store
    versions = app.config.get("VERSION_STORE") or VersionStore(app.config["PG_CONFIG_PATH"])
    app.extensions["image_manager_versions"] = versions

    def context():
        peer = request.remote_addr or "127.0.0.1"
        try:
            peer = str(ipaddress.ip_address(peer))
        except ValueError:
            peer = "127.0.0.1"
        if peer in trusted_proxy_ips:
            # 仅信任明确列出的反向代理，且该代理必须覆盖 X-Real-IP。
            try:
                peer = str(ipaddress.ip_address(request.headers.get("X-Real-IP", peer)))
            except ValueError:
                pass
        return {"ip": peer, "user_agent": request.user_agent.string[:300],
                "method": request.method, "path": request.path[:200]}

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def require_admin():
        if g.user["role"] != "admin":
            store.record(g.user, "security.access_denied", context(), outcome="denied")
            raise AuthError("仅管理员可以执行此操作。", 403)

    app.extensions["audit_context"] = context

    @app.before_request
    def authentication_boundary():
        # 不设置公开来源时只提供回环地址上的开发访问。
        if not public_origin:
            try:
                local_peer = ipaddress.ip_address(request.remote_addr or "").is_loopback
            except ValueError:
                local_peer = False
            if not local_peer or urlsplit(request.host_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise AuthError("请先配置 HTTPS 公网来源和固定会话密钥。", 400)
        g.user = None
        if request.endpoint == "health":
            return None
        token = session.get("token")
        if token:
            g.user = store.get_session(token)
            if not g.user:
                session.clear()
        if request.endpoint not in PUBLIC_ENDPOINTS and not g.user:
            if request.path.startswith("/api/"):
                raise AuthError("请先登录，或账号已被冻结、会话已过期。", 401)
            return redirect("/login")
        if request.path == "/admin" or request.path.startswith("/api/admin/"):
            require_admin()
        image_endpoints = {"index", "images", "images_xlsx", "skcs", "read_versions", "write_versions"}
        if request.endpoint in image_endpoints:
            permission = "images.edit" if request.endpoint == "write_versions" else "images.view"
            if g.user["role"] != "admin" and (permission not in g.user.get("permissions", []) or (permission == "images.edit" and g.user["role"] == "readonly")):
                store.record(g.user, "security.access_denied", context(), {"permissions": permission}, outcome="denied")
                raise AuthError("当前账号没有图片版本管理的对应权限。", 403)
        if request.path == "/orders" or request.path.startswith("/api/orders/"):
            permission = "orders.match" if request.method == "POST" and request.path.endswith("/manual-match") else "orders.view"
            if (g.user["role"] != "admin" and permission not in g.user.get("permissions", [])) or (permission == "orders.match" and g.user["role"] == "readonly"):
                store.record(g.user, "security.access_denied", context(), {"permissions": permission}, outcome="denied")
                raise AuthError("当前账号没有订单画稿模块的对应权限。", 403)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            expected = session.get("csrf", "")
            supplied = request.headers.get("X-CSRF-Token", "")
            if not expected or not supplied.isascii() or not hmac.compare_digest(expected, supplied):
                raise AuthError("安全校验失败，请刷新页面后重试。", 403)

    @app.after_request
    def security_headers_and_read_audit(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' https: http: data:; connect-src 'self'; frame-ancestors 'none'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        if public_https:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        # GET 操作由服务端确认并记录，不依赖页面主动上报。
        actions = {"home": "page.open", "index": "page.open", "admin_page": "admin.open", "skcs": "images.search",
                   "images": "images.read", "admin_users": "users.list", "admin_audit": "audit.read"}
        action = actions.get(request.endpoint)
        if action and getattr(g, "user", None) and request.method == "GET":
            details = {}
            for key in ("q", "skc"):
                if key in request.args:
                    details[key] = request.args.get(key, "")[:160]
            details["http_status"] = response.status_code
            try:
                store.record(g.user, action, context(), details,
                             outcome="success" if response.status_code < 400 else "failure")
            except Exception as error:
                app.logger.error("审计写入失败：%s", type(error).__name__)
                response.set_data(app.json.dumps({"error": "操作日志保存失败，请稍后重试。"}))
                response.content_type = "application/json"
                response.status_code = 503
        return response

    @app.errorhandler(AuthError)
    def auth_error(error):
        response = jsonify(error=str(error))
        response.status_code = error.status
        if error.status == 429:
            response.headers["Retry-After"] = "900"
        return response

    @app.get("/login")
    def login_page():
        if g.user:
            return redirect("/")
        return send_file(root / "image_manager_login.html", conditional=False, etag=False)

    @app.get("/api/auth/session")
    def auth_session():
        return jsonify(user=g.user, csrf_token=csrf_token())

    @app.post("/api/auth/login")
    def auth_login():
        body = json_body()
        result = store.login(body.get("username"), body.get("password"), context())
        old_token = session.get("token")
        if old_token:
            store.logout(old_token, context())
        session.clear()
        session.permanent = True
        session["token"] = result["token"]
        return jsonify(user=result["user"], csrf_token=csrf_token())

    @app.post("/api/auth/logout")
    def auth_logout():
        store.logout(session["token"], context())
        session.clear()
        return jsonify(ok=True)

    @app.post("/api/auth/password")
    def auth_password():
        body = json_body()
        store.change_password(session["token"], body.get("current_password"), body.get("new_password"), context())
        session.clear()
        return jsonify(ok=True)

    @app.get("/admin")
    def admin_page():
        return send_file(root / "image_manager_admin.html", conditional=False, etag=False)

    @app.get("/api/admin/users")
    def admin_users():
        return jsonify(users=store.list_users())

    @app.post("/api/admin/users")
    def admin_create_user():
        body = json_body()
        user = store.create_user(g.user["id"], body.get("username"), body.get("password"),
                                 body.get("display_name", ""), body.get("role", "user"), context())
        return jsonify(user=user), 201

    @app.patch("/api/admin/users/<int:user_id>")
    def admin_status_user(user_id):
        status = json_body().get("status")
        if not isinstance(status, str) or status not in {"active", "frozen"}:
            raise AuthError("状态仅允许 active 或 frozen。")
        return jsonify(user=store.set_user_status(g.user["id"], user_id, status, context()))

    @app.delete("/api/admin/users/<int:user_id>")
    def admin_delete_user(user_id):
        return jsonify(user=store.set_user_status(g.user["id"], user_id, "deleted", context()))

    @app.put("/api/admin/users/<int:user_id>/permissions")
    def admin_permissions(user_id):
        return jsonify(user=store.set_permissions(g.user["id"], user_id, json_body().get("permissions"), context()))

    @app.put('/api/admin/users/<int:user_id>/role')
    def admin_role(user_id):
        return jsonify(user=store.set_role(g.user['id'], user_id, json_body().get('role'), context()))

    @app.get("/api/admin/audit")
    def admin_audit():
        try:
            page = int(request.args.get("page", "1"))
        except ValueError:
            raise AuthError("页码必须为正整数。") from None
        if not 1 <= page <= 100000:
            raise AuthError("页码超出范围。")
        username = request.args.get("username", "").strip()
        action = request.args.get("action", "").strip()
        if len(username) > 64 or len(action) > 80:
            raise AuthError("查询条件过长。")
        return jsonify(store.list_audit(page=page, username=username, action=action))

    @app.post("/api/activity")
    def activity():
        body = json_body()
        action = body.get("action")
        details = body.get("details", {})
        if not isinstance(action, str) or action not in CLIENT_ACTIONS:
            raise AuthError("不支持该操作日志类型。")
        if not isinstance(details, dict) or not set(details).issubset(DETAIL_KEYS):
            raise AuthError("操作日志字段无效。")
        if any(not isinstance(value, (str, int, float, bool)) or len(str(value)) > 160
               for value in details.values()):
            raise AuthError("操作日志内容过长或格式无效。")
        store.record(g.user, action, context(), details, source="client")
        return jsonify(ok=True)

    @app.get("/api/versions")
    def read_versions():
        return jsonify(versions.read(g.user["id"], session["token"], context()))

    @app.put("/api/versions")
    def write_versions():
        return jsonify(versions.write(g.user["id"], session["token"], json_body(), context()))
