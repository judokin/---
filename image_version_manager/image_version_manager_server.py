"""Flask 图片版本管理服务；默认通过 Waitress 启动于 http://127.0.0.1:8765。"""

from __future__ import annotations

import argparse
from contextlib import closing
from getpass import getpass
from io import BytesIO
import os
from pathlib import Path
from urllib.parse import urlsplit
import webbrowser

from flask import Flask, jsonify, request, send_file, render_template
import pandas as pd
import psycopg2
from openpyxl import Workbook
from werkzeug.exceptions import BadRequest, HTTPException

import pg_set_excel_by_skc_size as matcher
import pg_v2_set_excel_by_skc_size as db_rules
try:
    from .image_manager_security import init_security
except ImportError:  # 兼容直接以脚本方式启动
    from image_manager_security import init_security


ROOT = Path(__file__).resolve().parent
USABLE_IMAGES = """
    status = 'success' AND COALESCE(url, '') <> ''
    AND (url_expire_at IS NULL OR url_expire_at > NOW())
"""


def read_rows(config_path: Path, query: str, params: tuple) -> list:
    config = matcher.load_pg_config(config_path)
    with closing(psycopg2.connect(**config)) as connection:
        connection.set_session(readonly=True, autocommit=False)
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '12s'")
            cursor.execute(query, params)
            return cursor.fetchall()


def safe_image_url(value: object) -> str:
    url = matcher.normalize_text(value)
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() in {"https", "http"} and parsed.hostname and not parsed.username:
            return url
    except ValueError:
        pass
    return ""


def search_skcs(query: str, config_path: Path) -> list[str]:
    # 转义 LIKE 通配符，只按用户输入的 SKC 前缀查找。
    prefix = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = read_rows(config_path, f"""
        SELECT DISTINCT skc FROM public.ods_fbm_image_upload
        WHERE skc ILIKE %s AND {USABLE_IMAGES}
        ORDER BY skc LIMIT 20
    """, (prefix,))
    return [row[0] for row in rows]


def image_payload(skc: str, config_path: Path) -> dict:
    rows = read_rows(config_path, f"""
        SELECT id, skc, file_name, url, size_label, image_type
        FROM public.ods_fbm_image_upload
        WHERE skc = %s AND {USABLE_IMAGES}
        ORDER BY id LIMIT 2001
    """, (skc,))
    if len(rows) > 2000:
        raise ValueError("该 SKC 的图片超过 2000 张，请先清理重复上传记录。")

    records, images = [], []
    for record_id, row_skc, raw_name, raw_url, raw_size, raw_type in rows:
        url = safe_image_url(raw_url)
        if not url:
            continue
        name = matcher.decoded_image_name(url, raw_name)
        image_type = matcher.infer_image_type(name, raw_type)
        size = matcher.normalize_size(raw_size)
        if image_type == "白底图":
            size = matcher.size_from_image_name(name) or size
        records.append({"SKC": row_skc, "文件名": name, "图片地址": url,
                        "尺寸": size, "图片类型": image_type})
        images.append({"id": str(record_id), "name": name, "url": url,
                       "size": size, "type": image_type})

    frame = pd.DataFrame(records, columns=["SKC", "文件名", "图片地址", "尺寸", "图片类型"])
    matches = {}
    for material in (matcher.RUG_MATERIAL, matcher.KITCHEN_MAT_MATERIAL, matcher.OUTDOOR_MAT_MATERIAL):
        version = db_rules.load_enabled_image_version(None, config_path, material)
        matches[material] = {
            size: db_rules.version_image_values(frame, rules, size)[0]
            for size, rules in version['rules_by_size'].items()
        }
        if '其他' in matches[material]:
            matches[material]['__other__'] = matches[material]['其他']
    return {"skc": skc, "count": len(images), "images": images, "matches": matches}


class InvalidSkcQuery(BadRequest):
    description = "请输入有效的 SKC（最多 160 个字符，参数只能出现一次）。"


def query_value(key: str) -> str:
    values = request.args.getlist(key)
    value = values[0].strip() if len(values) == 1 else ""
    if not value or len(value) > 160 or any(ord(char) < 32 for char in value):
        raise InvalidSkcQuery()
    return value


def create_app(config: dict | None = None) -> Flask:
    """WSGI 工厂：导入或创建应用时不连接数据库、不启动上架任务。"""
    app = Flask(__name__, static_folder=None)
    app.config.from_mapping(
        PG_CONFIG_PATH=os.environ.get("IMAGE_MANAGER_PG_CONFIG", str(matcher.DEFAULT_PG_CONFIG_PATH)),
        TRUSTED_HOSTS=[host.strip() for host in os.environ.get(
            "IMAGE_MANAGER_TRUSTED_HOSTS", "localhost,127.0.0.1,[::1]"
        ).split(",") if host.strip()],
        PUBLIC_ORIGIN=os.environ.get("IMAGE_MANAGER_PUBLIC_ORIGIN", "").rstrip("/"),
        MAX_CONTENT_LENGTH=1024 * 1024,
    )
    if config:
        app.config.update(config)
    if not app.config["TRUSTED_HOSTS"]:
        raise ValueError("IMAGE_MANAGER_TRUSTED_HOSTS 不能为空。")
    config_path = Path(app.config["PG_CONFIG_PATH"]).expanduser()
    app.config["PG_CONFIG_PATH"] = config_path if config_path.is_absolute() else ROOT / config_path
    public_origin = app.config["PUBLIC_ORIGIN"]
    if public_origin:
        parsed = urlsplit(public_origin)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("IMAGE_MANAGER_PUBLIC_ORIGIN 必须是完整站点来源，如 https://images.example.com")
    app.json.ensure_ascii = False

    @app.before_request
    def restrict_cross_site_requests():
        origin = request.headers.get("Origin")
        # TLS 可由反向代理终止；公开来源显式配置，不自动信任转发请求头。
        allowed_origin = app.config["PUBLIC_ORIGIN"] or request.host_url.rstrip("/")
        if ((origin and origin != allowed_origin)
                or request.headers.get("Sec-Fetch-Site") == "cross-site"):
            return jsonify(error="不允许跨站访问图片数据。"), 403

    init_security(app, ROOT)
    try:
        from .order_matching import register_orders
    except ImportError:
        from order_matching import register_orders
    register_orders(app, ROOT)

    @app.after_request
    def response_headers(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
        })
        return response

    @app.get("/")
    def home():
        return render_template("home.html")

    @app.get("/images")
    @app.get("/image_version_manager.html")
    def index():
        # 仅提供指定页面，不把脚本目录当作静态目录公开。
        return send_file(ROOT / "image_version_manager.html", mimetype="text/html",
                         conditional=False, etag=False)

    @app.get("/api/health")
    def health():
        return jsonify(ok=True, database="not_checked", framework="flask")

    @app.get("/api/skcs")
    def skcs():
        query = query_value("q")
        if len(query) < 2:
            return jsonify(skcs=[])
        return jsonify(skcs=search_skcs(query, app.config["PG_CONFIG_PATH"]))

    @app.get("/api/images")
    def images():
        return jsonify(image_payload(query_value("skc"), app.config["PG_CONFIG_PATH"]))

    @app.get("/api/images.xlsx")
    def images_xlsx():
        """将当前 SKC 的可用图片导出为 Excel，避免把数据库凭证暴露给浏览器。"""
        payload = image_payload(query_value("skc"), app.config["PG_CONFIG_PATH"])
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "图片链接"
        sheet.append(["图片名", "链接"])
        for image in payload["images"]:
            sheet.append([image["name"], image["url"]])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        sheet.column_dimensions["A"].width = 48
        sheet.column_dimensions["B"].width = 110
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        filename = f"{payload['skc']}.xlsx".replace("/", "_").replace("\\", "_")
        return send_file(output, as_attachment=True, download_name=filename,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.errorhandler(HTTPException)
    def http_error(error):
        messages = {400: "请求参数或访问域名无效。", 404: "页面不存在。", 405: "不支持该请求方法。"}
        # 保留 Werkzeug 生成的 Allow 等协议头。
        response = error.get_response()
        message = error.description if isinstance(error, InvalidSkcQuery) else messages.get(error.code, "请求失败。")
        response.data = app.json.dumps({"error": message})
        response.content_type = "application/json; charset=utf-8"
        return response

    @app.errorhandler(FileNotFoundError)
    @app.errorhandler(ValueError)
    def invalid_data(error):
        return jsonify(error="无法读取图片，请检查 SKC、pg.config 和该款图片记录。"), 400

    @app.errorhandler(psycopg2.Error)
    def database_error(error):
        app.logger.warning("管理站数据库请求失败：%s", type(error).__name__)
        return jsonify(error="数据库不可用，请检查 pg.config、网络、权限及登录系统建表 SQL 是否已执行。"), 503

    @app.errorhandler(Exception)
    def unexpected_error(error):
        # 不向客户端或日志输出可能含数据库凭证的底层异常文本。
        app.logger.error("图片请求异常：%s", type(error).__name__)
        return jsonify(error="图片读取失败，请检查图片数据格式后重试。"), 500

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("IMAGE_MANAGER_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=os.environ.get("IMAGE_MANAGER_PORT", "8765"))
    parser.add_argument("--threads", type=int, default=os.environ.get("IMAGE_MANAGER_THREADS", "4"))
    parser.add_argument("--pg-config", type=Path, help="优先于 IMAGE_MANAGER_PG_CONFIG 环境变量")
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--dev", action="store_true", help="使用 Flask 开发服务器（不启用调试器）")
    parser.add_argument("--create-admin", metavar="USERNAME", help="手动建表后，一次性创建首个管理员；密码交互输入")
    parser.add_argument("--display-name", default="管理员", help="首个管理员的显示名称")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.threads < 1:
        parser.error("端口必须为 1–65535，线程数必须大于 0。")
    app = create_app({"PG_CONFIG_PATH": args.pg_config} if args.pg_config else None)
    if args.create_admin:
        password = getpass("设置管理员密码（12–128 字符，不回显）：")
        confirmation = getpass("再次输入密码：")
        if password != confirmation:
            parser.error("两次输入的密码不一致。")
        try:
            from .image_manager_auth import AuthError
        except ImportError:
            from image_manager_auth import AuthError
        try:
            user = app.extensions["image_manager_auth"].bootstrap_admin(
                args.create_admin, password, args.display_name)
        except AuthError as error:
            parser.error(str(error))
        except (psycopg2.Error, OSError, ValueError):
            parser.error("管理员初始化失败，请检查数据库配置、权限及建表 SQL。")
        print(f"管理员已创建：{user['username']}。请启动网站后登录。")
        return
    browser_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    if ":" in browser_host and not browser_host.startswith("["):
        browser_host = f"[{browser_host}]"
    url = f"http://{browser_host}:{args.port}"
    if args.dev:
        if args.open_browser:
            webbrowser.open(url)
        app.run(host=args.host, port=args.port, debug=False, use_reloader=False)
        return
    from waitress import create_server

    # 先成功绑定端口再打开页面，端口冲突时不会误打开旧服务。
    server = create_server(app, host=args.host, port=args.port, threads=args.threads,
                           ident="image-manager", expose_tracebacks=False)
    print(f"Flask 图片版本管理（Waitress）：{url}", flush=True)
    if args.open_browser:
        webbrowser.open(url)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()


if __name__ == "__main__":
    main()
