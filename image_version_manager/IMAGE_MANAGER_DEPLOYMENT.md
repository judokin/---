# 图片版本管理：Flask 运行与部署

管理页面支持 Amazon、Wayfair、Walmart 的图片版本设计，通过 Flask 按 SKC 只读查询图片表，并显示阿里云图片缩略图。网站内置登录、管理员用户管理和 PostgreSQL 操作日志；未登录不能访问业务页面或图片 API。

账号角色支持管理员、普通用户和只读用户。只读用户可以读取共享版本、查询/预览 SKC，但不能新建、重命名、删除、启停、恢复、导入版本或拖动图片顺序；权限由服务端保存接口强制校验。

## 共享版本持久化升级（已上线）

2026-10-22 权限配置统一为四项：`images.view` 图片查看、预览及下载，`images.edit` 图片版本编辑，`orders.view` 订单画稿查看，`orders.match` 人工匹配。普通用户可分别开启模块；只读角色不能授予编辑/匹配权限。现有账号通过 `sql/migrate_image_permissions.sql` 一次性保留原图片权限，新建账号按角色预设图片权限，之后管理员可在同一个“模块权限”窗口调整。回填脚本仅本次升级执行一次，不要在用户授权调整后重复执行。只有订单权限的用户从首页进入订单模块。

2026-10-22 整合原 `D:\codex\pg_vector` 网页为 `/orders` 订单画稿模块：支持店铺、平台、匹配状态筛选、日期排序、分页、图片预览、候选画稿相似度搜索和人工新增匹配。统一使用现有登录、冻结/删除及审计系统，不复制原项目数据库密码或独立 Flask 会话配置。原 `pgv.py` 为独立嵌入 API 实验，`query_orders.py` 为终端 CSV 查询，均非网页业务入口，不作为网站启动代码导入。

升级需执行 `sql/migrate_order_permissions.sql`，为应用账号授予 `ods_order_msku` 的 SELECT / INSERT、其 id 序列 USAGE，以及 `ods_fbm_factory_prints` 的 SELECT。管理员拥有全部订单权限；其他用户默认不开启订单模块，在“用户与操作日志 → 模块权限”中授予 `orders.view`（查看和预览）和 `orders.match`（人工新增匹配）。人工匹配要求查看权限，只读角色禁止人工匹配。权限按每次请求重新读取；人工新增时再次锁定并验证用户，业务插入与审计写入同事务。筛选查询、候选搜索、预览、权限修改和拒绝访问均记录到现有日志。

新版将版本名称、启停、版本列表和各尺寸的完整图片排列规则，统一保存到 `public.listing_image_versions`。全部登录用户共享、均可修改；换电脑或账号后读取同一套配置。原始图片表仍只读，正式上架脚本暂不读取这里的版本设置。

2026-09-10 已由数据库管理员账号在目标库 `luyao` 创建版本表并执行最小授权。应用账号 `rpa` 的版本表 SELECT / INSERT / UPDATE / DELETE、序列 USAGE 及会话行锁列权限均已实测通过。新版已发布到 `/opt/image-manager/releases/20260910-1351`，`/opt/image-manager/current` 已切换，服务重启后保持 active；公网登录页和健康接口返回 200，匿名访问版本接口返回 401。

2026-09-11 已将共享版本 `2026圣诞专题v1` 更新为 11 个独立尺寸的圣诞图片排列，行版本由 4 更新为 5，并写入服务端维护审计。页面新增自定义文件名规则解析：依次匹配 `primary` 和 `alternatives`，忽略大小写、空格、`×/X` 及全角加号差异，支持“封面图5X7客厅”或“5X7客厅”任一命名。更新发布到 `/opt/image-manager/releases/20260911-1520`，服务及公网入口验证正常。

2026-10-08 增加 `readonly` 只读账号角色：可登录、读取共享版本和预览 SKC，服务端拒绝所有版本写入操作；管理员页面可创建该角色。数据库执行 `sql/migrate_readonly_role.sql` 后，更新发布到 `/opt/image-manager/releases/20261008-1608-readonly`，`/opt/image-manager/current` 已切换，服务状态 active，公网登录页返回 200，匿名版本接口返回 401。

以下步骤用于今后在新环境部署；当前服务器已完成第 1–3 步：

1. DBA 在 `pg.config` 对应数据库执行 `sql/create_listing_image_versions.sql`，再执行 `sql/grant_listing_image_versions.sql`。已有表不要重复建表；授权脚本适用于现有 `rpa` 账号。不要重建认证表、重置管理员或修改图片表。已有认证表升级只读角色时，额外执行一次 `sql/migrate_readonly_role.sql`。
2. 核对版本表 SELECT / INSERT / UPDATE / DELETE、序列 USAGE，以及 `image_manager_sessions.expires_at` 的 UPDATE 权限。后者仅用于事务内 `FOR SHARE` 行锁，实际不会延长会话。
3. 备份应用，将 `image_version_manager.html`、`image_manager_security.py`、新增 `image_manager_versions.py` 一同发布并重启 `image-manager.service`，保留现有依赖、数据库配置及固定会话密钥。不要只更新 HTML，也不要重跑首次安装或 HTTP 切换脚本。
4. 第一次登录空库不会自动写默认值。选择使用默认规则初始化，或在原浏览器中选择使用本机旧版本初始化，确认后才写库。该操作影响所有用户，只能对尚为空的共享配置执行一次。
5. 其他域名、端口、浏览器或账号的旧配置，先在那里导出 JSON。新站初始化后通过「导入配置」迁移；导入会替换全部共享配置，需要确认。旧浏览器缓存不被覆盖或删除，也可导出备份。
6. 改名或拖动后等待「数据库已同步」，刷新或换账号验证。多人同时保存返回 409 并读取最新数据，由用户重新操作；请求超时等无法确认提交结果时，先「刷新共享版本」再操作。

普通编辑即时保存。只有服务器事务成功才显示成功，版本修改和服务端审计日志一并提交。窗口重新获得焦点或每分钟空闲检查时重新读取，也可手动刷新。`localStorage` 只保存个人选中平台、材质、版本、尺寸等视图偏好，以及尚未迁移的旧配置备份。

已通过离线回归及真实 PostgreSQL 临时表验证：初始化、读取、规则来源与顺序、触发器、冲突、启用切换、审计失败回滚、删除和会话撤销。临时表测试不修改任何 `public` 业务表，不能替代上线前的正式表及权限核对。

## 本次服务器部署记录（2026-09-09）

- 目标服务器：`118.178.190.98`，Ubuntu 22.04；按用户要求暂时使用 IP。
- 按最新要求配置 HTTP 入口：`http://118.178.190.98:8765/login`。原 80、443、8000、8080 的业务不替换。
- 程序：`/opt/image-manager/releases/20260909-1045`，当前版本链接 `/opt/image-manager/current`。
- 独立环境：`/opt/image-manager/venv`；非 root 运行账户：`image-manager`。
- 服务：`image-manager.service`，已设置开机启动；Nginx 监听 `0.0.0.0:8765`，应用后端只监听 `127.0.0.1:8766`。
- 配置：`/etc/image-manager/pg.config` 为 `root:image-manager / 0640`，固定密钥文件 `/etc/image-manager/service.env` 为 `root:root / 0600`，均不在网页目录内。
- 验证：本地 57 项 Python 测试和 9 项页面尺寸规则测试通过；服务器新增认证配置的 34 项测试通过。此前已验证服务账户能连接数据库，读取现有管理员、审计表及样例 SKC 的 31 张图片；本次代理登录页返回 200，首页跳转登录 302，匿名图片 API 返回 401，缺少 CSRF 或跨站请求返回 403。
- **外网已验证可访问（2026-09-09）**：用户调整云安全组后，公网 `http://118.178.190.98:8765/login` 实测返回 200。应用后端 8766 仍只监听回环地址，不对公网开放。
- **HTTP 为临时显式配置**：登录密码和会话不加密传输。建议安全组限制为可信办公公网 IP，并尽快升级 HTTPS。已有管理员、权限、CSRF、登录限流和审计均保留，未重置管理员密码。
- 当前 HTTP 配置：`/etc/nginx/conf.d/image-manager.conf`；服务端口覆盖：`/etc/systemd/system/image-manager.service.d/public-http.conf`。本次修改前的应用及环境文件备份在 `/var/backups/image-manager/http-8765-4w3l3jwb`，该目录仅 root 可访问。
- 图片版本重命名入口已更新到线上；本次通过 17 项页面逻辑测试和 57 项 Python 回归测试，服务器离线验证受保护页面返回更新后的文件。仅原子替换管理页，无需重启服务；旧页面备份在 `/var/backups/image-manager/rename-20260909-1225/image_version_manager.html`。
- 现有 Nginx 80 服务仅增加 ACME 验证路径的 include；原文件已备份到 `/var/backups/image-manager/20260909-1045/nginx-default`。该修改不改变原业务路由。

部署配置位于 `deploy/image-manager/`。`prepare_server.py` 仅用于首次安装，遇到已有部署会拒绝覆盖；不要对当前部署重复运行。该目录不保存任何密码或实际会话密钥。

### HTTP 入口配置与后续 HTTPS 升级

`deploy/image-manager/image-manager-http.nginx.conf` 和 `image-manager-http.override.conf` 是当前 HTTP 部署配置。环境文件保留原固定随机密钥，并设置：

```ini
IMAGE_MANAGER_PUBLIC_ORIGIN=http://118.178.190.98:8765
IMAGE_MANAGER_ALLOW_INSECURE_HTTP=1
```

`enable_http_entry.py` 是针对当前已有服务器的切换脚本：备份应用与环境文件，安装 HTTP 入口和后端端口覆盖，检查服务与 Nginx；失败时分别尝试恢复原配置。已有入口文件时拒绝重复执行，不输出密钥或数据库密码。当前切换已执行，无需再次运行。

原 HTTPS 方案由于 Let's Encrypt staging 验证连接公网 TCP 80 超时，尚未签发证书，也未启用证书续期 timer。下面仅为**后续升级 HTTPS**的步骤，不是当前 HTTP 访问的前置条件。

升级时先确认安全组允许证书机构访问 TCP 80，以及用户访问 TCP 8443。**如果 80 端口原业务有 IP 白名单，不要直接扩大其访问范围；应先保留原业务限制，只向公网开放 ACME 验证路径。**

证书使用独立 Certbot 环境与配置目录，不影响其他站点的证书。在服务器执行以下 staging 校验；成功后才去掉 `--dry-run` 签发正式证书：

```bash
/opt/image-manager-certbot/bin/certbot certonly --dry-run \
  --non-interactive --agree-tos --register-unsafely-without-email \
  --webroot --webroot-path /var/lib/image-manager-acme \
  --preferred-profile shortlived --ip-address 118.178.190.98 \
  --cert-name image-manager-ip \
  --config-dir /etc/image-manager/letsencrypt \
  --work-dir /var/lib/image-manager-certbot \
  --logs-dir /var/log/image-manager-certbot
```

正式证书生成后，先把 `deploy/image-manager/image-manager.nginx.conf` 中各处后端地址改为 `127.0.0.1:8766`，保留当前后端端口覆盖文件；用该 HTTPS 配置替换 HTTP 的 `/etc/nginx/conf.d/image-manager.conf`（两者不能同时安装，以免限流区定义冲突）。执行 `nginx -t` 成功后再重载。同时将环境文件中的 `IMAGE_MANAGER_PUBLIC_ORIGIN` 改为 `https://118.178.190.98:8443`，删除 HTTP opt-in 或设为 `0`，重启应用。全程保留原会话密钥，完成后关闭云安全组 TCP 8765 入口。没有有效证书时不要安装 HTTPS Nginx 配置，以免影响现有 Nginx 的启动或重载。

续期服务及 timer 文件已安装，但等待正式证书后才启用。Deploy hook 已安装到 `/etc/image-manager/letsencrypt/renewal-hooks/deploy/10-reload-nginx`，续期成功后执行 `nginx -t` 和平滑重载。完成正式证书后启用并验证：

```bash
systemctl enable --now image-manager-cert-renew.timer
/opt/image-manager-certbot/bin/certbot renew --dry-run --run-deploy-hooks \
  --config-dir /etc/image-manager/letsencrypt \
  --work-dir /var/lib/image-manager-certbot \
  --logs-dir /var/log/image-manager-certbot
systemctl list-timers image-manager-cert-renew.timer
```

日常检查命令：

```bash
systemctl status image-manager --no-pager
journalctl -u image-manager -n 50 --no-pager
journalctl -u image-manager-cert-renew -n 50 --no-pager
```

IP 证书为短期证书，必须保持自动续期和证书验证路径可用；无联系邮箱的首次申请仅用于当前部署，后续可配置运维邮箱。依据 [Let's Encrypt 官方 IP 证书指南](https://letsencrypt.org/2026/03/11/shorter-certs-certbot)。

## 文件与依赖

部署时将以下文件放在同一目录：

- `image_version_manager_server.py`：Flask 应用工厂、图片 API、Waitress 启动入口。
- `image_version_manager.html`：管理页面。
- `image_manager_security.py`、`image_manager_auth.py`：权限边界、会话、账号和审计存储。
- `image_manager_versions.py`：共享版本校验、数据库读写、并发控制及同事务审计。
- `image_manager_login.html`、`image_manager_admin.html`：登录、用户管理和日志页面。
- `sql/create_image_manager_auth.sql`：由数据库管理员手动执行的登录系统建表 SQL。
- `sql/create_listing_image_versions.sql`、`sql/grant_listing_image_versions.sql`：版本表建表及应用账号授权。
- `pg_set_excel_by_skc_size.py`、`pg_v2_set_excel_by_skc_size.py`：共用图片数据读取和数据库版本规则解析；尺寸、名称及顺序统一读取 `listing_image_versions` 中的启用配置，不再回退硬编码规则。
- `requirements-image-manager.txt`：管理服务依赖。

Python 3.10+；管理服务不依赖 Excel、Windows RPA 或飞书登录。服务器需能连接 PostgreSQL，用户浏览器需能访问数据库中保存的图片 URL。

## 首次安装：手动建表与初始化管理员

1. 在 `pg.config` 对应数据库中手动执行 `sql/create_image_manager_auth.sql`。它创建账号、会话、审计三张新表，不改动图片表，也不创建默认账号。已有同名表时会失败并回滚，不要重复执行。
2. 按 SQL 末尾的授权模板，为应用配置专用数据库账号。图片表只授予 SELECT，审计表只授予 SELECT / INSERT；不要使用超级用户运行公网服务。
3. 安装依赖，使用交互命令创建第一位管理员：

```powershell
python -m pip install -r requirements-image-manager.txt
python image_version_manager_server.py --create-admin admin --display-name "管理员"
```

密码在终端输入两次，不回显，不放在命令行历史里。用户名为 3–64 位英文、数字、`_`、`.`、`-`，统一小写；密码长度为 12–128 字符，建议使用密码管理器生成。初始化仅允许在账号表为空时执行，后续账号通过管理员页面添加。没有默认用户名密码、公开注册或自动建表接口。

`sql/create_listing_image_versions.sql` 是独立的版本表，与三张身份认证表不同；新版依赖该表和授权才能读取和保存共享配置，详见顶部升级步骤。

## 本机启动

在项目目录执行：

```powershell
python -m pip install -r requirements-image-manager.txt
python image_version_manager_server.py --open-browser
```

或双击 `启动图片版本管理.bat`。批处理优先使用 `.venv-image-manager\Scripts\python.exe`，不存在时使用 PATH 中的 Python。

默认访问 `http://127.0.0.1:8765`。默认启动的是 Flask + Waitress，关闭调试器；数据库配置默认读取脚本同目录的 `pg.config`。

首次访问跳到 `/login`，登录后进入管理页面。管理员可以从页面右上角进入 `/admin`，添加用户、冻结/解冻、删除用户及查看日志；新增账号时可选择“只读用户 · 版本查看与 SKC 预览”。普通用户不能直接调用管理员接口，普通用户仍可修改共享版本。只读用户只能读取和预览，服务端会拒绝版本写入请求。删除为软删除：禁止继续登录、撤销会话，但保留历史日志和用户名；删除的用户名不能再次注册。禁止冻结或删除当前登录的管理员，并保护最后一位可用管理员。

重命名图片版本：选择平台、材质和版本，点击「重命名」，输入 1–40 字符后「保存名称」或回车；取消或 Esc 不保存。保存期间禁止重复提交，新版在数据库及审计事务成功后更新页面，保留版本 ID、启用状态和图片规则。其他用户、其他电脑刷新后可见新名称。空白、超长或失败草稿不会显示成已保存，本机偏好存储失败不影响已提交的数据库配置。

冻结、删除、修改密码都会撤销该用户全部会话；服务端每次请求重新校验状态，已打开页面在下一次操作、窗口重新获得焦点或定期校验时退出。会话固定有效期 8 小时。用户可以自行修改密码，修改后重新登录。

可选参数：

```powershell
python image_version_manager_server.py --host 127.0.0.1 --port 8765 --threads 4 --pg-config "D:\private\pg.config"
```

本地开发时可加 `--dev` 使用 Flask 开发服务器。正式部署使用默认 Waitress 入口。

## 环境配置

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `IMAGE_MANAGER_PG_CONFIG` | 脚本同目录 `pg.config` | 数据库配置文件路径；相对路径以脚本目录为基准 |
| `IMAGE_MANAGER_HOST` | `127.0.0.1` | 自带启动入口监听地址 |
| `IMAGE_MANAGER_PORT` | `8765` | 自带启动入口端口 |
| `IMAGE_MANAGER_THREADS` | `4` | Waitress 工作线程数 |
| `IMAGE_MANAGER_TRUSTED_HOSTS` | `localhost,127.0.0.1,[::1]` | 允许的访问域名或 IP，逗号分隔，不带协议、路径或端口 |
| `IMAGE_MANAGER_PUBLIC_ORIGIN` | 空 | 反向代理后的浏览器访问来源，例如 `https://images.example.com`；用于校验 Origin |
| `IMAGE_MANAGER_ALLOW_INSECURE_HTTP` | 关闭 | 仅设置为 `1` 才允许公网 HTTP 来源；临时使用，不加密密码及会话，建议限制访问 IP |
| `IMAGE_MANAGER_SECRET_KEY` | 仅本地可临时生成 | 至少 32 字符的随机签名密钥；公网必填，多进程与重启必须保持一致 |
| `IMAGE_MANAGER_TRUSTED_PROXY_IPS` | 空 | 可以提供真实客户端 IP 的代理地址，例如 `127.0.0.1,::1`；只接受这些代理覆盖后的 `X-Real-IP` |

命令行参数优先于对应环境变量。服务读取进程环境变量，不会自动加载 `.env` 文件。Flask 工厂仅处理应用配置；通过外部 WSGI 命令运行时，由该命令自行指定监听地址、端口和线程数。

`pg.config` 沿用现有格式，如 `host`、`port`、`dbname`、`user`、`password`；也支持原有中文配置名。将真实配置放在服务器受限目录中，通过 `IMAGE_MANAGER_PG_CONFIG` 指定。不要作为网页静态文件发布。

本地不设置固定密钥时会生成仅存于进程内的临时密钥，重启后重新登录。没有配置 `IMAGE_MANAGER_PUBLIC_ORIGIN` 时只接受回环主机名与回环来源 IP。公网默认必须配置 HTTPS 来源和固定密钥；临时 HTTP 必须额外显式设置 `IMAGE_MANAGER_ALLOW_INSECURE_HTTP=1`，仍不能省略固定密钥。生成密钥可用 `python -c "import secrets; print(secrets.token_urlsafe(48))"`，将结果保存在服务器受限的环境配置中，不要提交 Git 或粘贴到群聊。

## Linux 服务器示例

假设程序放在 `/opt/image-manager`，数据库配置另放在 `/etc/image-manager/pg.config`。在程序目录执行：

```bash
python3 -m venv .venv-image-manager
.venv-image-manager/bin/python -m pip install -r requirements-image-manager.txt
export IMAGE_MANAGER_PG_CONFIG=/etc/image-manager/pg.config
export IMAGE_MANAGER_TRUSTED_HOSTS=images.example.com,localhost,127.0.0.1
export IMAGE_MANAGER_PUBLIC_ORIGIN=https://images.example.com
export IMAGE_MANAGER_TRUSTED_PROXY_IPS=127.0.0.1,::1
# IMAGE_MANAGER_SECRET_KEY 从受限的服务环境配置注入，不在脚本中硬编码。
.venv-image-manager/bin/python image_version_manager_server.py
```

将示例域名改成真实域名。后端仍监听回环地址，由服务器已有的 HTTPS 反向代理转发到 `127.0.0.1:8765`。本页面使用 `/api/...` 路径，按独立域名的根路径部署。

Nginx 的 HTTPS `server` 中可使用下面的转发配置；配置有效证书，并将 HTTP 重定向到 HTTPS：

```nginx
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_read_timeout 40s;
}
```

应用不自动信任 `X-Forwarded-*` 请求头。代理保留真实 Host，并通过 `IMAGE_MANAGER_PUBLIC_ORIGIN` 显式声明外部 HTTPS 来源。仅把实际代理地址加入 `IMAGE_MANAGER_TRUSTED_PROXY_IPS`，代理必须覆盖 `X-Real-IP`，不能原样转发浏览器提供的值。后端端口禁止从公网直连；如果前面还有 CDN，先配置 Nginx 的可信真实 IP 解析。

HTTPS 公网模式自动启用 Secure、HttpOnly、SameSite=Lax 会话 Cookie 和 HSTS；显式 HTTP 模式仅关闭 Cookie 的 Secure 和 HSTS，保留 HttpOnly、SameSite 及全部认证校验。登录和所有写操作校验 CSRF；密码使用 Werkzeug scrypt 散列，数据库只保存随机会话令牌的 SHA-256 散列。登录失败按账号（5 次 / 15 分钟）和来源 IP（20 次 / 15 分钟）限制。仍需在反向代理增加登录接口限流、请求体限制，配置 HTTPS、备份、更新依赖和服务器防火墙。当前实机部署状态见文档顶部。

如需 systemd 常驻运行，可以按以下模板创建服务，替换账户与路径后再启用：

```ini
[Unit]
Description=Image version manager (Flask)
After=network.target

[Service]
Type=simple
User=image-manager
WorkingDirectory=/opt/image-manager
Environment=IMAGE_MANAGER_PG_CONFIG=/etc/image-manager/pg.config
Environment=IMAGE_MANAGER_TRUSTED_HOSTS=images.example.com,localhost,127.0.0.1
Environment=IMAGE_MANAGER_PUBLIC_ORIGIN=https://images.example.com
Environment=IMAGE_MANAGER_TRUSTED_PROXY_IPS=127.0.0.1,::1
EnvironmentFile=/etc/image-manager/service.env
ExecStart=/opt/image-manager/.venv-image-manager/bin/python image_version_manager_server.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

应用工厂也可交给其他 WSGI 进程管理方式，例如：

```bash
waitress-serve --host=127.0.0.1 --port=8765 --threads=4 --call image_version_manager_server:create_app
```

`/etc/image-manager/service.env` 内设置 `IMAGE_MANAGER_SECRET_KEY=实际随机密钥`，限制为服务账户和管理员可读。使用工厂不会启动浏览器、连接数据库或运行上架流程；登录、会话校验、操作日志以及图片查询请求会访问数据库。

## 接口与检查

| 方法 / 路径 | 作用 |
| --- | --- |
| `GET /login` | 登录页面 |
| `GET /api/auth/session` | 当前用户和 CSRF 令牌；匿名只返回空用户与 CSRF |
| `POST /api/auth/login` | 登录 |
| `POST /api/auth/logout` / `/api/auth/password` | 注销 / 修改自己的密码 |
| `GET /` 或 `/image_version_manager.html` | 管理页面 |
| `GET /api/health` | 服务存活检查，不连接数据库，响应含 `framework: "flask"` |
| `GET /api/skcs?q=DT5001` | SKC 前缀查询，最多 20 个候选 |
| `GET /api/images?skc=DT5001-V7ORANGE` | 图片元数据与三个材质、各尺寸的原始槽位匹配结果 |
| `GET /api/versions` | 读取全部共享版本和快照校验号，需有效登录 |
| `PUT /api/versions` | 校验快照后保存全部共享配置及操作审计，需有效登录及 CSRF |
| `GET /admin` | 管理员专用页面 |
| `GET /api/admin/users` / `POST /api/admin/users` | 管理员查询 / 创建用户 |
| `PATCH /api/admin/users/<id>` / `DELETE /api/admin/users/<id>` | 管理员冻结或解冻 / 软删除用户 |
| `GET /api/admin/audit` | 管理员按用户名、操作类型分页查询日志 |
| `POST /api/activity` | 页面上报导航、导出等操作；不是保存版本配置的接口 |

图片查询保持参数化、只读事务、连接和查询超时，并过滤上传失败、空链接及过期记录。版本和审计使用写事务，读取版本也记录访问日志。配置文件、数据库不作为静态目录公开。

运行不依赖真实数据库的回归检查：

```powershell
python -B -m unittest discover -s tests -p "test_image*.py" -v
node --test tests/test_image_version_manager_sizes.cjs tests/test_image_version_manager_rename.cjs
```

显式运行 PostgreSQL 临时表检查（读取数据库配置、不写 `public` 业务表，需 TEMP 权限）：

```powershell
python -B image_version_manager/tests/check_image_manager_versions_pg.py --pg-config "D:\private\pg.config"
```

## 当前边界

- 新版账号、登录会话、操作日志及版本规则保存在 PostgreSQL；图片表只读。线上升级状态见顶部，数据库步骤未完成前仍是旧版。
- 共享配置覆盖三个平台、三种材质，每范围最多启用一个版本。非空库若缺少平台或材质，读取报错，不悄悄补默认数据。
- 三明治户外垫按 `2.5X8`、`3X5`、`5X7`、`6X9`、`8X10`、`9X12` 六个尺寸独立调整图片顺序。加载本机旧配置或导入旧 JSON 时，原 `5X7 / 6X9`、`8X10 / 9X12` 合并组自动拆分，保留版本信息与已调整的顺序；各尺寸之后互不影响。
- 为防止不同账号读取旧配置，匿名时期未隔离的旧缓存不会自动分配给登录用户，旧键不会删除。需要迁移时先备份原配置 JSON，再由对应用户导入。
- 迁移域名、端口或协议后，连接同一数据库即可读取共享配置；个人视图偏好及旧版未入库数据不跨来源共享，应在原地址导出旧 JSON 后迁移。
- 审计区分 `server`（登录、用户管理、图片查询、共享版本读取和变更等后端记录）与 `client`（导航、导出等上报）。版本实际差异记录为 `version.create/rename/update/delete`，并有 `config.save` 汇总。旧版客户端日志不证明入库，审计也不是完整配置快照备份。
- 审计记录操作人、时间、类型、对象、结果、IP 和受限元数据，不记录密码、会话令牌或完整图片签名 URL。没有网站删除日志的入口；日志保留期限、过期会话清理和备份由数据库管理员安排。
- 原始阿里云图片链接的访问权限由 OSS 自身控制。网站登录保护元数据接口，不会使已公开或已分享的图片 URL 自动变成私有；严格图片权限需要另配私有桶和短时签名。
- 页面启用版本尚未影响正式上架脚本；Wayfair、Walmart 的正式上传字段仍待确认。
- 本次服务器部署进度见本文顶部记录；没有 Git 提交。

实现参考：[Flask 安全配置](https://flask.palletsprojects.com/en/stable/web-security/)、[Werkzeug 密码散列](https://werkzeug.palletsprojects.com/en/stable/utils/#werkzeug.security.generate_password_hash)、[Flask 的 Waitress 部署说明](https://flask.palletsprojects.com/en/stable/deploying/waitress/)。
