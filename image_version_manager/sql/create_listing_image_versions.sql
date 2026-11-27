-- 图片版本管理：单表建表脚本（PostgreSQL 10+）
-- 由使用者手动执行。只创建表、索引、注释与审计触发器，不插入业务数据。
-- 一行 = 一个平台 + 一种材质 + 一个版本；包含此版本下所有尺寸的规则。
-- 如已有同名对象，脚本会报错并回滚，避免跳过不兼容的旧结构。

BEGIN;

CREATE TABLE public.listing_image_versions (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    platform              varchar(20) NOT NULL,
    material_direction    varchar(100) NOT NULL,
    version_key           text NOT NULL,
    version_name          varchar(100) NOT NULL,
    description           text NOT NULL DEFAULT '',
    is_enabled            boolean NOT NULL DEFAULT false,
    rules_schema_version  smallint NOT NULL DEFAULT 1,
    rules_config          jsonb NOT NULL DEFAULT '{
        "slot_order": [
            "主图片 URL", "其他图片 URL1", "其他图片 URL2",
            "其他图片 URL3", "其他图片 URL4", "其他图片 URL5",
            "其他图片 URL6", "其他图片 URL7", "其他图片 URL8", "样本图片 URL"
        ],
        "groups": []
    }'::jsonb,
    revision              bigint NOT NULL DEFAULT 1,
    created_at            timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at            timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT ck_listing_image_versions_platform
        CHECK (platform IN ('amazon', 'wayfair', 'walmart')),
    CONSTRAINT ck_listing_image_versions_material
        CHECK (material_direction = btrim(material_direction) AND material_direction <> ''),
    CONSTRAINT ck_listing_image_versions_key
        CHECK (version_key = btrim(version_key) AND version_key <> ''),
    CONSTRAINT ck_listing_image_versions_name
        CHECK (version_name = btrim(version_name) AND version_name <> ''),
    CONSTRAINT ck_listing_image_versions_schema
        CHECK (rules_schema_version > 0),
    CONSTRAINT ck_listing_image_versions_revision
        CHECK (revision > 0),
    -- CASE 显式拒绝缺字段、JSON null 及非数组，避免 CHECK 的 NULL 语义绕过校验。
    CONSTRAINT ck_listing_image_versions_config
        CHECK (
            CASE WHEN jsonb_typeof(rules_config) = 'object'
                      AND jsonb_typeof(rules_config -> 'slot_order') = 'array'
                      AND jsonb_typeof(rules_config -> 'groups') = 'array'
                 THEN jsonb_array_length(rules_config -> 'slot_order') > 0
                 ELSE false
            END
        ),
    CONSTRAINT ck_listing_image_versions_enabled_rules
        CHECK (
            NOT is_enabled OR
            CASE WHEN jsonb_typeof(rules_config -> 'groups') = 'array'
                 THEN jsonb_array_length(rules_config -> 'groups') > 0
                 ELSE false
            END
        ),
    CONSTRAINT uq_listing_image_versions_key
        UNIQUE (platform, material_direction, version_key)
);

-- 同一平台、同一材质最多一个启用版本；允许全部关闭。
CREATE UNIQUE INDEX uq_listing_image_versions_enabled
    ON public.listing_image_versions (platform, material_direction)
    WHERE is_enabled;

COMMENT ON TABLE public.listing_image_versions IS
    '上架图片规则版本：一行保存一个平台、材质、版本的所有尺寸及图片排列规则。';
COMMENT ON COLUMN public.listing_image_versions.id IS '数据库自增主键。';
COMMENT ON COLUMN public.listing_image_versions.platform IS '上架平台：amazon / wayfair / walmart。';
COMMENT ON COLUMN public.listing_image_versions.material_direction IS
    '材质方向，如印花地毯、仿羊绒厨房垫、三明治户外垫；可扩展新材质。';
COMMENT ON COLUMN public.listing_image_versions.version_key IS
    '稳定版本标识，对应页面 version.id；在平台+材质内唯一，改显示名称不修改此值。';
COMMENT ON COLUMN public.listing_image_versions.version_name IS
    '可自由修改的显示名称；名称允许重复，识别版本使用 id / version_key。';
COMMENT ON COLUMN public.listing_image_versions.description IS '版本说明。';
COMMENT ON COLUMN public.listing_image_versions.is_enabled IS '启用状态，默认关闭。';
COMMENT ON COLUMN public.listing_image_versions.rules_schema_version IS
    'rules_config 的结构版本，当前为 1；不同于页面 schemaVersion 或版本显示名称。';
COMMENT ON COLUMN public.listing_image_versions.rules_config IS
    '结构为 {slot_order:[],groups:[],version_order:0}。version_order为同平台+材质内的版本排列序号，省略按0读取。groups沿用label/sizes/rules；rule保存primary/alternatives/type/source。图片顺序按slot_order和rules[target_slot]读取，不依赖JSONB对象键顺序。';
COMMENT ON COLUMN public.listing_image_versions.revision IS
    '行级变更计数；任意UPDATE自动加1。共享API根据全部行的id、revision和内容生成快照校验号，持锁比较后原子保存，过期快照返回409。';
COMMENT ON COLUMN public.listing_image_versions.created_at IS '创建时间（带时区）；更新时保持原值。';
COMMENT ON COLUMN public.listing_image_versions.updated_at IS '最后更新时间（带时区）；UPDATE 触发器自动刷新。';

-- DEFAULT 时间只处理 INSERT；触发器统一处理网页保存及手工 UPDATE 的审计字段。
CREATE FUNCTION public.set_listing_image_version_audit()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.created_at := OLD.created_at;
    NEW.updated_at := clock_timestamp();
    NEW.revision := OLD.revision + 1;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_listing_image_versions_audit
    BEFORE UPDATE ON public.listing_image_versions
    FOR EACH ROW
    EXECUTE PROCEDURE public.set_listing_image_version_audit();

COMMIT;
