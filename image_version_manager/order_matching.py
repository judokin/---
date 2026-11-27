"""订单画稿模块，共用管理站会话、数据库配置和审计。"""
from contextlib import closing, contextmanager
from difflib import SequenceMatcher
import re
from urllib.parse import urlsplit

from flask import Blueprint, current_app, g, jsonify, render_template, request, session
import psycopg2
import pg_set_excel_by_skc_size as matcher
try:
    from .image_manager_auth import AuthError
except ImportError:
    from image_manager_auth import AuthError


@contextmanager
def database():
    with closing(psycopg2.connect(**matcher.load_pg_config(current_app.config['PG_CONFIG_PATH']))) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '20s'")
                yield cursor


def audit(action, details=None, cursor=None):
    store = current_app.extensions['image_manager_auth']
    context = current_app.extensions['audit_context']()
    if cursor is not None:
        store._audit(cursor, g.user, action, context, details)
    else:
        store.record(g.user, action, context, details)


def text_arg(key, default=''):
    values = request.args.getlist(key)
    if len(values) > 1:
        raise AuthError('查询参数重复。')
    value = request.args.get(key, default).strip()
    if len(value) > 160 or any(ord(c) < 32 for c in value):
        raise AuthError('查询条件无效。')
    return value


def page_arg():
    try:
        page = int(text_arg('page', '1'))
    except ValueError:
        raise AuthError('页码无效。')
    if not 1 <= page <= 100000:
        raise AuthError('页码超出范围。')
    return page


def safe_url(value):
    try:
        parsed = urlsplit(value or '')
        return value if parsed.scheme in {'http', 'https'} and parsed.hostname and not parsed.username else ''
    except ValueError:
        return ''


def register_orders(app, root):
    bp = Blueprint('orders', __name__, template_folder=str(root / 'templates'))

    @bp.get('/orders')
    def index():
        sort = text_arg('sort', 'desc')
        if sort not in {'asc', 'desc'}:
            raise AuthError('排序无效。')
        store, platform = text_arg('store_name'), text_arg('platform_name')
        msku = text_arg('msku')
        status, page = text_arg('match_status', 'matched'), page_arg()
        if status not in {'', 'matched', 'unmatched'}:
            raise AuthError('匹配状态无效。')
        conditions, params = [], []
        for column, value in [('store_name', store), ('platform_name', platform)]:
            if value:
                conditions.append(f'o.{column} = %s')
                params.append(value)
        if msku:
            conditions.append('o.msku ILIKE %s')
            params.append(f'%{msku}%')
        if status:
            conditions.append('f.file_name IS ' + ('NOT NULL' if status == 'matched' else 'NULL'))
        join = ' FROM public.ods_order_msku o LEFT JOIN public.ods_fbm_factory_prints f ON o.match_sku = f.match_msku'
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        with database() as cursor:
            cursor.execute('SELECT count(*)' + join + where, params)
            total = cursor.fetchone()[0]
            cursor.execute('SELECT o.id AS order_msku_id, o.dd, o.store_name, o.platform_name, o.msku, o.match_sku, f.file_name, o.material, f.url' + join + where + f' ORDER BY o.dd {sort.upper()} NULLS LAST, o.id, f.file_name, f.url LIMIT 200 OFFSET %s', [*params, (page-1)*200])
            columns = [c.name for c in cursor.description]
            rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
            cursor.execute('SELECT DISTINCT store_name, platform_name FROM public.ods_order_msku ORDER BY store_name, platform_name')
            options = cursor.fetchall()
        for row in rows:
            row['url'] = safe_url(row['url'])
        audit('orders.read', {'store_name': store, 'platform_name': platform, 'msku': msku, 'match_status': status, 'page': page})
        return render_template('orders.html', rows=rows, total=total, page=page, page_size=200, total_pages=max(1, (total+199)//200), stores=sorted({r[0] for r in options if r[0]}), platforms=sorted({r[1] for r in options if r[1]}), sort_order=sort, store_name=store, platform_name=platform, msku=msku, match_status=status, can_match=g.user['role'] == 'admin' or (g.user['role'] != 'readonly' and 'orders.match' in g.user.get('permissions', [])))

    @bp.get('/api/orders/candidates')
    def candidates():
        source_id = request.args.get('source_id', type=int)
        if not source_id or source_id < 1:
            raise AuthError('原记录编号无效。')
        keyword, page = text_arg('q'), page_arg()
        with database() as cursor:
            cursor.execute('SELECT msku, match_sku FROM public.ods_order_msku WHERE id = %s', (source_id,))
            source = cursor.fetchone()
            if not source:
                raise AuthError('原记录不存在。', 404)
            cursor.execute("SELECT DISTINCT file_name, url, match_msku FROM public.ods_fbm_factory_prints WHERE file_name IS NOT NULL AND NULLIF(trim(match_msku), '') IS NOT NULL AND strpos(lower(file_name), lower(%s)) > 0 ORDER BY file_name, match_msku, url LIMIT 1001", (keyword,))
            files = cursor.fetchall()
        truncated = len(files) > 1000
        files = files[:1000]
        normalize = lambda v: re.sub(r'[^A-Z0-9]', '', (v or '').upper())
        target = normalize(source[1] or source[0])
        items = [dict(file_name=n, url=safe_url(u), match_msku=k, score=round(100*SequenceMatcher(None, target, normalize(k)).ratio(), 1)) for n,u,k in files]
        items.sort(key=lambda r: (-r['score'], r['file_name'], r['url'] or ''))
        audit('orders.candidates', {'source_id': source_id, 'q': keyword, 'page': page})
        return jsonify(items=items[(page-1)*50:page*50], total=len(items), page=page, truncated=truncated)

    @bp.post('/api/orders/manual-match')
    def manual_match():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise AuthError('请提交有效的 JSON。')
        source_id, name, key = data.get('source_id'), data.get('file_name'), data.get('match_msku')
        if type(source_id) is not int or source_id < 1 or any(not isinstance(v, str) or not v.strip() or len(v) > 1000 for v in (name,key)):
            raise AuthError('请选择有效的画稿。')
        with database() as cursor:
            # 锁定并重新检查用户，权限变更和业务写入按数据库事务排序。
            cursor.execute('SELECT role, status, permissions FROM public.image_manager_users WHERE id = %s FOR UPDATE', (g.user['id'],))
            user = cursor.fetchone()
            if not user or user[1] != 'active' or user[0] == 'readonly' or (user[0] != 'admin' and 'orders.match' not in user[2]):
                raise AuthError('人工匹配权限已失效。', 403)
            cursor.execute("SELECT id FROM public.ods_order_msku WHERE id = %s", (source_id,))
            if not cursor.fetchone():
                raise AuthError('原记录不存在。', 404)
            cursor.execute("SELECT 1 FROM public.ods_fbm_factory_prints WHERE file_name = %s AND match_msku = %s AND NULLIF(trim(match_msku), '') IS NOT NULL", (name,key))
            if not cursor.fetchone():
                raise AuthError('画稿已失效，请重新选择。', 409)
            cursor.execute('''INSERT INTO public.ods_order_msku (dd, store_name, platform_name, msku, match_sku, material, global_order_no)
                SELECT dd, store_name, platform_name, msku, %s, material, global_order_no FROM public.ods_order_msku WHERE id = %s
                ON CONFLICT (msku, match_sku) DO NOTHING RETURNING id''', (key,source_id))
            inserted = cursor.fetchone()
            audit('orders.manual_match', {'source_id': source_id, 'filename': name, 'match_msku': key, 'count': int(bool(inserted))}, cursor)
        return jsonify(message='已新增匹配记录' if inserted else '匹配记录已存在')

    @bp.post('/api/orders/material')
    def update_material():
        data = request.get_json(silent=True)
        source_id = data.get('source_id') if isinstance(data, dict) else None
        material = data.get('material') if isinstance(data, dict) else None
        if type(source_id) is not int or source_id < 1:
            raise AuthError('记录编号无效。')
        if not isinstance(material, str) or len(material) > 200 or any(ord(c) < 32 for c in material):
            raise AuthError('材质内容无效。')
        with database() as cursor:
            cursor.execute('SELECT role, status, permissions FROM public.image_manager_users WHERE id = %s FOR UPDATE', (g.user['id'],))
            user = cursor.fetchone()
            if not user or user[1] != 'active' or user[0] == 'readonly' or (user[0] != 'admin' and 'orders.match' not in user[2]):
                raise AuthError('材质编辑权限已失效。', 403)
            value = material.strip()
            cursor.execute('UPDATE public.ods_order_msku SET material = %s WHERE id = %s RETURNING id', (value or None, source_id))
            if not cursor.fetchone():
                raise AuthError('记录不存在。', 404)
            audit('orders.material_update', {'source_id': source_id, 'material': value}, cursor)
        return jsonify(message='材质已保存。', material=value)

    @bp.post('/api/orders/material-batch')
    def update_material_batch():
        data = request.get_json(silent=True)
        ids = data.get('source_ids') if isinstance(data, dict) else None
        material = data.get('material') if isinstance(data, dict) else None
        if not isinstance(ids, list) or not ids or len(ids) > 500 or any(type(value) is not int or value < 1 for value in ids):
            raise AuthError('请选择 1 至 500 条有效记录。')
        if not isinstance(material, str) or len(material) > 200 or any(ord(c) < 32 for c in material):
            raise AuthError('材质内容无效。')
        ids = list(dict.fromkeys(ids))
        value = material.strip()
        with database() as cursor:
            cursor.execute('SELECT role, status, permissions FROM public.image_manager_users WHERE id = %s FOR UPDATE', (g.user['id'],))
            user = cursor.fetchone()
            if not user or user[1] != 'active' or user[0] == 'readonly' or (user[0] != 'admin' and 'orders.match' not in user[2]):
                raise AuthError('材质编辑权限已失效。', 403)
            cursor.execute('UPDATE public.ods_order_msku SET material = %s WHERE id = ANY(%s) RETURNING id', (value or None, ids))
            updated = [row[0] for row in cursor.fetchall()]
            audit('orders.material_batch_update', {'source_id': ','.join(map(str, ids)), 'material': value, 'count': len(updated)}, cursor)
        return jsonify(message=f'已保存 {len(updated)} 条记录。', count=len(updated), material=value)

    @bp.post('/api/orders/preview')
    def preview():
        body = request.get_json(silent=True)
        source_id = body.get('source_id') if isinstance(body, dict) else None
        if type(source_id) is not int or source_id < 1:
            raise AuthError('记录编号无效。')
        with database() as cursor:
            cursor.execute('SELECT id FROM public.ods_order_msku WHERE id = %s', (source_id,))
            if not cursor.fetchone():
                raise AuthError('记录不存在。', 404)
        audit('orders.preview', {'source_id': source_id})
        return jsonify(ok=True)

    app.register_blueprint(bp)
