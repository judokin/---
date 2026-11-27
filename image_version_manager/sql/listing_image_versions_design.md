# 图片版本顺序：单表设计

由 DBA 依次执行同目录的 `create_listing_image_versions.sql` 和 `grant_listing_image_versions.sql`，创建表并授予应用权限；已有表不要重复建表。Flask 新版通过 `image_manager_versions.py` 读写此表，所有登录用户共享，不按账号隔离。脚本不导入页面数据，首次迁移见 `../IMAGE_MANAGER_DEPLOYMENT.md`。

## 一行保存什么

一行代表“一个平台 + 一种材质 + 一个图片版本”，该版本中所有尺寸的规则都保存到这一行。

例如，下面是四条不同记录：

| 平台 | 材质 | 稳定标识 | 显示名称 | 启用 |
| --- | --- | --- | --- | --- |
| amazon | 印花地毯 | rug-v1 | 常规图片版 | 是 |
| amazon | 印花地毯 | rug-v2 | 场景图优先版 | 否 |
| walmart | 印花地毯 | rug-v1 | Walmart 首版 | 否 |
| amazon | 三明治户外垫 | outdoor-v1 | 户外庭院版 | 是 |

同一平台、材质内的 `version_key` 唯一。允许不同平台复用 `rug-v1`，也允许修改显示名称。`version_name` 不承担唯一标识职责。

## 字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint identity | 数据库主键 |
| `platform` | varchar(20) | amazon、wayfair、walmart |
| `material_direction` | varchar(100) | 中文材质方向，支持以后增加材质 |
| `version_key` | text | 稳定版本标识，对应页面版本对象的 `id` |
| `version_name` | varchar(100) | 可编辑版本名称 |
| `description` | text | 版本说明 |
| `is_enabled` | boolean | 是否启用，默认 false |
| `rules_schema_version` | smallint | 规则 JSON 的结构版本，初始为 1 |
| `rules_config` | jsonb | 所有尺寸的槽位与图片规则 |
| `revision` | bigint | 防止多人保存时相互覆盖，更新自动递增 |
| `created_at` / `updated_at` | timestamptz | 创建时间、更新时间 |

只保存版本规则，实际图片仍由 `public.ods_fbm_image_upload` 提供。预览 SKC、临时签名 URL、当前选中页签等不存入版本记录；同一版本可以用于多个 SKC。

## 图片排列如何保存

`rules_config` 包含：

- `slot_order`：目标位置的显示／读取顺序，使用数组明确顺序。
- `version_order`：当前版本在同平台、材质列表中的位置，从 0 开始；旧记录省略时按 0 读取。
- `groups`：尺寸分组数组，沿用页面的 `label`、`sizes`、`rules`。
- `rules[目标位置]`：这个位置应使用的完整图片规则，包括 `primary`、`alternatives`、`type`、`source`。

当前页面拖动时，固定目标位置不变，整条图片规则移动到另一个位置。例如把主图拖到其他图片 URL3 后，应保存新的 `rules["其他图片 URL3"]` 及其原有 `source`；不能只保存名称或交换 `slot_order`。

`source` 是原始匹配规则标识，不是图片 URL：

```json
{"material": "印花地毯", "size": "2X5", "slot": "主图片 URL"}
```

它让后续接口能重新按 SKC 解析同一条规则。只保存 SKC 或 URL 会把通用规则与某款图片绑定，并可能保存已经过期的签名链接。

下面是一个只包含 `2X5` 尺寸的完整配置示例，其他尺寸继续追加到 `groups` 数组中：

```json
{
  "slot_order": ["主图片 URL", "其他图片 URL1", "其他图片 URL2", "其他图片 URL3", "其他图片 URL4", "其他图片 URL5", "其他图片 URL6", "其他图片 URL7", "其他图片 URL8", "样本图片 URL"],
  "version_order": 0,
  "groups": [
    {
      "label": "2X5",
      "sizes": ["2X5"],
      "rules": {
        "主图片 URL": {
          "primary": "2X5 主图片", "alternatives": [], "type": "尺寸+类型",
          "source": {"material": "印花地毯", "size": "2X5", "slot": "主图片 URL"}
        },
        "其他图片 URL1": {
          "primary": "2X5 其他图片1", "alternatives": [], "type": "尺寸+类型",
          "source": {"material": "印花地毯", "size": "2X5", "slot": "其他图片 URL1"}
        },
        "其他图片 URL2": {
          "primary": "2X5 白底图", "alternatives": [], "type": "尺寸+类型",
          "source": {"material": "印花地毯", "size": "2X5", "slot": "其他图片 URL2"}
        },
        "其他图片 URL3": {
          "primary": "5X7 或 120X170 主图片1", "alternatives": [], "type": "尺寸+类型",
          "source": {"material": "印花地毯", "size": "2X5", "slot": "其他图片 URL3"}
        },
        "其他图片 URL4": {
          "primary": "5X7 或 120X170 其他图片1", "alternatives": [], "type": "尺寸+类型",
          "source": {"material": "印花地毯", "size": "2X5", "slot": "其他图片 URL4"}
        },
        "其他图片 URL5": {
          "primary": "5X7 或 120X170 其他图片2", "alternatives": [], "type": "尺寸+类型",
          "source": {"material": "印花地毯", "size": "2X5", "slot": "其他图片 URL5"}
        },
        "其他图片 URL6": {
          "primary": "2X3门口", "alternatives": ["2X3玄关", "2X3 主图片"], "type": "优先匹配",
          "source": {"material": "印花地毯", "size": "2X5", "slot": "其他图片 URL6"}
        },
        "其他图片 URL7": {"primary": "留空", "alternatives": [], "type": "不写入"},
        "其他图片 URL8": {"primary": "留空", "alternatives": [], "type": "不写入"},
        "样本图片 URL": {
          "primary": "特殊尺寸的样本图片", "alternatives": [], "type": "图片类型",
          "source": {"material": "印花地毯", "size": "2X5", "slot": "样本图片 URL"}
        }
      }
    }
  ]
}
```

印花地毯的 `2X5`、`2X6`、`2X7`、`5X7`、`8X10` 分别保存为独立分组；厨房垫可以沿用 `sizes: ["全部尺寸"]`。三明治户外垫按 `2.5X8`、`3X5`、`5X7`、`6X9`、`8X10`、`9X12` 独立保存。

这 10 个槽位是当前编辑器的内部位置。Wayfair、Walmart 可以先沿用进行设计；不代表已确认这两个平台的上传字段或图片数量限制。

## 与当前页面的数据映射

| 当前页面 | 数据库 |
| --- | --- |
| 平台 key（`amazon` 等） | `platform` |
| 材质显示名（例如 `印花地毯`） | `material_direction` |
| `version.id` | `version_key` |
| `version.name` | `version_name` |
| `version.description` | `description` |
| `version.enabled` | `is_enabled` |
| 全局 `slots` + `version.groups` | `rules_config.slot_order` + `rules_config.groups` |
| 当前的“刚刚修改”等文字 | 由 `updated_at` 格式化，不存该文字 |

读取数据库后还原版本列表。页面 `schemaVersion: 4` 表示整个页面配置及 JSON 导入导出格式，不应直接填到 `rules_schema_version`。

## 保存与启用约定

1. 新建／复制：生成新的 `version_key`，复制整份 `rules_config`，默认关闭。
2. 改名：只改 `version_name`，保留稳定标识。
3. `GET /api/versions` 返回全部版本和整体快照 `revision`（64 位散列，不是行内 bigint）。`PUT /api/versions` 提交完整九个“平台＋材质”范围的版本、快照校验号和操作类型。服务端获得事务 advisory lock 和表写锁后比较全部行的 ID、变更计数及内容；过期快照返回 409，不写入旧草稿，页面重新读取后由用户重做。新增、删除和手工 SQL 变动也包含在校验范围内。
4. 同事务先关闭将被替换的启用行，再删除、新增或更新版本，避免启用唯一索引冲突。只更新真正变化的行，触发器维护行级变更计数和时间；配置及服务端操作日志一起提交，审计失败全部回滚。
5. API 校验平台、材质、完整槽位、来源字段、尺寸标准化及重复尺寸、规则结构、启用唯一性和长度。每范围最多 100 版本、每版最多 50 分组，请求不超过 1 MB。非空库缺少任一平台或材质会报错，不悄悄补默认规则。
6. 空表读取不自动初始化。用户确认“默认规则”或“本机旧版本”后才初始化；只允许基于空表最新快照执行一次，防止两个用户同时初始化相互覆盖。

表约束允许关闭且空分组的草稿，但当前 API 与页面均拒绝空 `groups`，新建版本复制已有完整规则。表为名称预留 100 字符，API 和页面均限制名称 40 字符、说明 160 字符。手动写入不符合 API 校验的记录会导致读取报错，请勿只插入上述示例中的单个范围。复制版本相互独立；`revision` 不代表可恢复全部历史快照。

PostgreSQL 的 `JSONB` 不保留对象键顺序，因此通过数组和显式目标位置还原排列：[JSON 类型说明](https://www.postgresql.org/docs/current/datatype-json.html)。单个平台、材质最多一个启用版本通过部分唯一索引实现：[部分索引说明](https://www.postgresql.org/docs/current/indexes-partial.html)。
