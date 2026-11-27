"""Shared PostgreSQL image versions: validated snapshots, atomic writes and audit.

No schema creation or default-data writes occur during application startup.
"""

import hashlib
import json
import re

from psycopg2.extras import Json

try:
    from .image_manager_auth import AuthError, AuthStore, _lock_key, token_hash
except ImportError:  # 兼容直接导入
    from image_manager_auth import AuthError, AuthStore, _lock_key, token_hash


PLATFORMS = ("amazon", "wayfair", "walmart")
MATERIALS = {"rug": "印花地毯", "kitchen": "仿羊绒厨房垫", "outdoor": "三明治户外垫"}
MATERIAL_KEYS = {value: key for key, value in MATERIALS.items()}
SLOTS = ("主图片 URL", *(f"其他图片 URL{i}" for i in range(1, 9)), "样本图片 URL")
MAX_CONFIG_BYTES = 1_000_000
OPERATIONS = frozenset({"version.create", "version.rename", "version.delete", "version.reorder",
                        "version.enable", "version.disable", "version.reset", "config.import", "config.initialize"})
VERSION_COLUMNS = "id, platform, material_direction, version_key, version_name, description, is_enabled, rules_schema_version, rules_config, revision, updated_at"


def text_value(value, label, limit, allow_empty=False):
    if not isinstance(value, str):
        raise AuthError(f"{label}必须是文本。")
    value = value.strip()
    if (not value and not allow_empty) or len(value) > limit or any(ord(char) < 32 for char in value):
        raise AuthError(f"{label}不能为空、包含控制字符或超过 {limit} 个字符。")
    return value


def object_keys(value, required, optional=()):
    if not isinstance(value, dict) or not set(required).issubset(value) or not set(value).issubset(set(required) | set(optional)):
        raise AuthError("图片版本字段不完整或包含不支持的字段。")


def validate_versions(versions, complete=True):
    if not isinstance(versions, list) or not 1 <= len(versions) <= 900:
        raise AuthError("图片版本列表必须包含 1–900 个版本。")
    if len(json.dumps(versions, ensure_ascii=False).encode("utf-8")) > MAX_CONFIG_BYTES:
        raise AuthError("版本配置超过 1 MB，请减少版本或规则数量。", 413)
    clean, keys, counts, enabled = [], set(), {}, set()
    for item in versions:
        object_keys(item, {"platform", "material", "id", "name", "description", "enabled", "groups"})
        platform, material = item["platform"], item["material"]
        if not isinstance(platform, str) or not isinstance(material, str) or platform not in PLATFORMS or material not in MATERIALS:
            raise AuthError("平台或材质不支持。")
        key = text_value(item["id"], "版本标识", 160)
        scope = (platform, material)
        identity = (*scope, key)
        if identity in keys:
            raise AuthError("同一平台、材质内存在重复的版本标识。")
        keys.add(identity)
        counts[scope] = counts.get(scope, 0) + 1
        if counts[scope] > 100 or type(item["enabled"]) is not bool:
            raise AuthError("每种材质最多 100 个版本，启用状态必须为布尔值。")
        if item["enabled"]:
            if scope in enabled:
                raise AuthError("同一平台和材质只能启用一个版本。")
            enabled.add(scope)
        groups = item["groups"]
        if not isinstance(groups, list) or not 1 <= len(groups) <= 50:
            raise AuthError("每个版本必须包含 1–50 个尺寸分组。")
        normalized_groups, seen_sizes = [], set()
        for group in groups:
            object_keys(group, {"label", "sizes", "rules"})
            label = text_value(group["label"], "尺寸分组名称", 100)
            if not isinstance(group["sizes"], list) or not 1 <= len(group["sizes"]) <= 50:
                raise AuthError("尺寸列表无效。")
            sizes = []
            for size in group["sizes"]:
                size = text_value(size, "尺寸", 100).upper().replace("×", "X").replace(" ", "")
                if size in seen_sizes:
                    raise AuthError("同一版本的尺寸不能重复。")
                seen_sizes.add(size)
                sizes.append(size)
            object_keys(group["rules"], set(SLOTS))
            rules = {}
            for slot in SLOTS:
                rule = group["rules"][slot]
                object_keys(rule, {"primary", "alternatives", "type"}, {"source"})
                if not isinstance(rule["alternatives"], list) or len(rule["alternatives"]) > 30:
                    raise AuthError("图片候选名称最多 30 个。")
                result = {
                    "primary": text_value(rule["primary"], "图片名称", 300),
                    "alternatives": [text_value(value, "候选图片名称", 300) for value in rule["alternatives"]],
                    "type": text_value(rule["type"], "匹配方式", 40),
                }
                if "source" in rule:
                    source = rule["source"]
                    object_keys(source, {"material", "size", "slot"})
                    if (not isinstance(source["material"], str) or not isinstance(source["slot"], str)
                            or source["material"] not in MATERIAL_KEYS or source["slot"] not in SLOTS):
                        raise AuthError("图片规则来源无效。")
                    result["source"] = {"material": source["material"], "slot": source["slot"],
                                        "size": text_value(source["size"], "来源尺寸", 100).upper().replace("×", "X").replace(" ", "")}
                rules[slot] = result
            normalized_groups.append({"label": label, "sizes": sizes, "rules": rules})
        clean.append({"platform": platform, "material": material, "id": key,
                      "name": text_value(item["name"], "版本名称", 40),
                      "description": text_value(item["description"], "版本说明", 160, allow_empty=True),
                      "enabled": item["enabled"], "groups": normalized_groups})
    if complete and set(counts) != {(platform, material) for platform in PLATFORMS for material in MATERIALS}:
        raise AuthError("共享配置必须包含三个平台、三种材质的版本，不能误删整个材质。")
    return clean


def snapshot(rows):
    # Include content as well as row IDs/revisions: even manual SQL edits without
    # the intended trigger must not bypass optimistic concurrency protection.
    signature = json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
    revision = hashlib.sha256(signature.encode("utf-8")).hexdigest()
    versions = []
    for row in rows:
        config = row["rules_config"]
        if (row["rules_schema_version"] != 1 or not isinstance(config, dict)
                or config.get("slot_order") != list(SLOTS) or row["material_direction"] not in MATERIAL_KEYS):
            raise AuthError("数据库中的图片版本结构不兼容，请先检查版本表。", 503)
        order = config.get("version_order", 0)
        if type(order) is not int or not 0 <= order < 100:
            raise AuthError("数据库中的版本排列序号无效。", 503)
        versions.append({"platform": row["platform"], "material": MATERIAL_KEYS[row["material_direction"]],
                         "id": row["version_key"], "name": row["version_name"],
                         "description": row["description"], "enabled": row["is_enabled"],
                         "groups": config.get("groups"), "updatedAt": str(row["updated_at"]), "order": order})
    versions.sort(key=lambda value: (value["platform"], value["material"], value["order"]))
    if versions:
        try:
            validate_versions([{key: value for key, value in version.items() if key not in {"updatedAt", "order"}}
                               for version in versions])
        except AuthError as error:
            raise AuthError("数据库中的图片版本内容无效，请先检查版本表。", 503) from error
    for version in versions:
        version.pop("order")
    return {"revision": revision, "versions": versions, "shared": True}


class VersionStore(AuthStore):
    """Reuses the existing connection/transaction and audit helpers."""

    @staticmethod
    def _authorize(cursor, actor_id, token):
        # Same user -> session lock order as account revocation. Re-check in the
        # write transaction, not only in Flask's earlier authentication request.
        if not isinstance(token, str) or not 32 <= len(token) <= 128:
            raise AuthError("会话已失效，请重新登录。", 401)
        cursor.execute("SELECT id, username, role, status, permissions FROM public.image_manager_users WHERE id = %s FOR SHARE", (actor_id,))
        actor = cursor.fetchone()
        if not actor or actor["status"] != "active":
            raise AuthError("账号已不可用，请重新登录。", 401)
        cursor.execute("""SELECT user_id FROM public.image_manager_sessions
                          WHERE token_hash = %s AND user_id = %s AND expires_at > NOW() FOR SHARE""",
                       (token_hash(token), actor_id))
        if not cursor.fetchone():
            raise AuthError("会话已失效，请重新登录。", 401)
        return actor

    @staticmethod
    def _rows(cursor):
        cursor.execute(f"SELECT {VERSION_COLUMNS} FROM public.listing_image_versions ORDER BY id")
        return [dict(row) for row in cursor.fetchall()]

    def read(self, actor_id, token, context):
        with self._transaction() as cursor:
            actor = self._authorize(cursor, actor_id, token)
            if actor["role"] != "admin" and "images.view" not in actor.get("permissions", []):
                raise AuthError("没有图片版本查看权限。", 403)
            result = snapshot(self._rows(cursor))
            self._audit(cursor, actor, "versions.read", context, {"count": len(result["versions"])}, target_type="image_versions")
            return result

    def write(self, actor_id, token, payload, context):
        object_keys(payload, {"revision", "versions", "action"})
        revision, action = payload["revision"], payload["action"]
        if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
            raise AuthError("缺少有效的共享版本校验号，请刷新页面。")
        if not isinstance(action, str) or action not in OPERATIONS:
            raise AuthError("不支持该图片版本操作。")
        versions = validate_versions(payload["versions"])
        with self._transaction() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_lock_key("image-manager-shared-versions"),))
            actor = self._authorize(cursor, actor_id, token)
            if actor.get("role") == "readonly" or (actor.get("role") != "admin" and not {"images.view", "images.edit"}.issubset(actor.get("permissions", []))):
                # 先提交拒绝审计，再向客户端返回 403；只读账号不能依赖前端限制。
                self._audit(cursor, actor, "security.access_denied", context,
                            {"reason": "readonly_user_cannot_write_versions"},
                            outcome="denied", target_type="image_versions")
                cursor.connection.commit()
                raise AuthError("当前账号没有图片版本编辑权限。", 403)
            # Also coordinate manual SQL writers; lock before taking the snapshot.
            cursor.execute("LOCK TABLE public.listing_image_versions IN SHARE ROW EXCLUSIVE MODE")
            rows = self._rows(cursor)
            if snapshot(rows)["revision"] != revision:
                raise AuthError("共享版本已被其他用户修改，请刷新共享版本后重新操作。", 409)
            if (action == "config.initialize") != (not rows):
                raise AuthError("共享版本初始化状态已变化，请刷新页面。", 409)
            old = {(row["platform"], row["material_direction"], row["version_key"]): row for row in rows}
            desired, positions = {}, {}
            for version in versions:
                scope = (version["platform"], MATERIALS[version["material"]])
                position = positions.get(scope, 0)
                positions[scope] = position + 1
                key = (*scope, version["id"])
                desired[key] = {"version_name": version["name"], "description": version["description"],
                                "is_enabled": version["enabled"], "rules_schema_version": 1,
                                "rules_config": {"slot_order": list(SLOTS), "groups": version["groups"], "version_order": position}}
            # Disable only outgoing active rows first, avoiding the partial unique
            # index conflict regardless of the order of the requested versions.
            for key, row in old.items():
                if row["is_enabled"] and not desired.get(key, {}).get("is_enabled", False):
                    cursor.execute("UPDATE public.listing_image_versions SET is_enabled = false WHERE id = %s", (row["id"],))
            for key, row in old.items():
                if key not in desired:
                    cursor.execute("DELETE FROM public.listing_image_versions WHERE id = %s", (row["id"],))
                    self._audit_version(cursor, actor, "version.delete", context, key, row)
            for key, record in desired.items():
                previous = old.get(key)
                if previous and all(previous[field] == value for field, value in record.items()):
                    continue
                values = (record["version_name"], record["description"], record["is_enabled"], Json(record["rules_config"]))
                if previous:
                    cursor.execute("""UPDATE public.listing_image_versions SET version_name = %s, description = %s,
                                      is_enabled = %s, rules_config = %s WHERE id = %s""", (*values, previous["id"]))
                    changed = [field for field, value in record.items() if previous[field] != value]
                    event = "version.rename" if changed == ["version_name"] else "version.update"
                    self._audit_version(cursor, actor, event, context, key, record, previous)
                else:
                    cursor.execute("""INSERT INTO public.listing_image_versions
                                      (platform, material_direction, version_key, version_name, description, is_enabled, rules_config)
                                      VALUES (%s, %s, %s, %s, %s, %s, %s)""", (*key, *values))
                    self._audit_version(cursor, actor, "version.create", context, key, record)
            self._audit(cursor, actor, "config.save", context, {"count": len(versions), "description": action}, target_type="image_versions")
            return snapshot(self._rows(cursor))

    def _audit_version(self, cursor, actor, action, context, key, record, previous=None):
        details = {"platform": key[0], "material_direction": key[1], "version_id": key[2],
                   "version_name": record["version_name"], "enabled": record["is_enabled"]}
        if previous:
            details["previous_name"] = previous["version_name"]
        self._audit(cursor, actor, action, context, details, target_type="image_version", target_id=key[2])
