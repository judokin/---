// 页面事件/保存逻辑的离线单元测试：不启动浏览器，不连接服务器或数据库。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const html = fs.readFileSync(path.join(__dirname, "..", "image_version_manager.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const plain = value => JSON.parse(JSON.stringify(value));

function harness({ platform = "amazon", material = "rug" } = {}) {
  const nodes = new Map(), requests = [], storage = new Map();
  const environment = { failStorage: false, responder: null, redirected: "", cloud: null, confirmed: true };
  function element(selector) {
    if (!nodes.has(selector)) {
      const listeners = new Map();
      nodes.set(selector, {
        value: "", textContent: "", innerHTML: "", disabled: false, open: false,
        style: {}, dataset: {}, classList: { add() {}, remove() {}, toggle() {} },
        setAttribute() {}, removeAttribute() {}, focus() {}, select() {}, reset() {},
        querySelectorAll() { return []; },
        addEventListener(type, handler) { listeners.set(type, handler); },
        async emit(type, event = {}) {
          event.preventDefault ||= () => { event.defaultPrevented = true; };
          await listeners.get(type)?.(event);
          return event;
        },
        showModal() { this.open = true; },
        close() { this.open = false; listeners.get("close")?.(); }
      });
    }
    return nodes.get(selector);
  }
  const context = vm.createContext({
    document: {
      querySelector: selector => selector === "dialog[open]" ? [...nodes.values()].find(node => node.open) || null : element(selector),
      querySelectorAll(selector) {
        return selector === "dialog[open]" ? [...nodes.values()].filter(node => node.open) : [];
      },
      body: element("body")
    },
    location: { protocol: "file:", replace(url) { environment.redirected = url; } },
    localStorage: {
      getItem(key) { return storage.get(key) ?? null; },
      setItem(key, value) {
        if (environment.failStorage) throw new Error("quota exceeded");
        storage.set(key, value);
      }
    },
    setTimeout() { return 1; }, clearTimeout() {}, TextEncoder,
    confirm() { return environment.confirmed; },
    fetch: async (url, options = {}) => {
      const request = { url, ...options, payload: options.body ? JSON.parse(options.body) : null };
      requests.push(request);
      if (environment.responder) return environment.responder(request);
      return environment.respond(request);
    }
  });
  vm.runInContext(script + `
    state = initialState();
    currentUser = { id: 42, username: "test-user", role: "user" };
    userStorageKey = STORAGE_KEY + ":user:42";
    csrfToken = "test-csrf";
    sharedRevision = "a".repeat(64);
    sharedReady = true;
    globalThis.page = {
      getState: () => state,
      getVersion: selectedVersion,
      rename: raw => renameVersion(selectedVersion(), raw),
      reload: loadSharedVersions,
      initialize: initializeShared,
      runAction,
      move: moveRule,
      group: selectedGroup,
      createCopy,
      versions: () => versionsFromState(state),
      setLegacy: value => { legacyState = migrateState(value); legacyRaw = JSON.stringify(value); },
      setPreview: value => { preview.data = value; preview.imagesByUrl = new Map(value.images.map(image => [image.url, image])); },
      matched: matchedImage,
      ready: () => sharedReady,
      revision: () => sharedRevision,
      clearView: () => { state = undefined; },
      storageKey: () => userStorageKey,
      render,
    };
  `, context);
  context.page.getState().activePlatform = platform;
  context.page.getState().activeMaterial = material;
  environment.cloud = { revision: "a".repeat(64), versions: plain(context.page.versions()), shared: true };
  environment.respond = request => {
    if (request.url === "/api/versions" && request.method === "PUT") {
      if (request.payload.revision !== environment.cloud.revision) return { ok: false, status: 409, json: async () => ({ error: "共享版本冲突" }) };
      environment.cloud = { revision: "b".repeat(64), versions: plain(request.payload.versions).map(v => ({ ...v, updatedAt: "数据库时间" })), shared: true };
    }
    return { ok: true, status: 200, json: async () => plain(request.url === "/api/versions" ? environment.cloud : { ok: true }) };
  };
  context.page.render();
  return { ...context.page, element, requests, storage, environment };
}

test("页面有明确的重命名按钮、名称表单及保存/取消入口", () => {
  assert.match(html, /id="renameVersionButton"[^>]*>重命名<\/button>/);
  assert.match(html, /<dialog id="renameVersionDialog" aria-labelledby="renameVersionHeading">/);
  assert.match(html, /id="renameVersionName"[^>]*maxlength="40"[^>]*required/);
  assert.match(html, /id="saveRenameVersion" type="submit">保存名称/);
  assert.match(html, /id="cancelRenameVersion" type="button">取消/);
});

test("所有平台/材质都能重命名；数据库保存后刷新保留，本机只存选择偏好", async () => {
  for (const platform of ["amazon", "wayfair", "walmart"]) {
    for (const material of ["rug", "kitchen", "outdoor"]) {
      const page = harness({ platform, material });
      const expected = plain(page.getState());
      for (const value of Object.values(expected.platforms)) for (const group of Object.values(value.materials)) for (const version of group.versions) version.updatedAt = "数据库时间";
      const changed = expected.platforms[platform].materials[material].versions[0];
      changed.name = "新图片版本";
      assert.equal(await page.rename("  新图片版本  "), true);
      assert.deepEqual(plain(page.getState()), expected);
      assert.equal(page.storage.get(page.storageKey()), undefined);
      assert.doesNotMatch(page.storage.get(`${page.storageKey()}:view`), /新图片版本|"rules"/);
      assert.match(page.storageKey(), /:user:42$/);
      assert.equal(page.element("#versionTitle").textContent, "新图片版本");
      assert.match(page.element("#versionList").innerHTML, /新图片版本/);
      assert.equal(page.requests.length, 1);
      assert.equal(page.requests[0].url, "/api/versions");
      assert.equal(page.requests[0].method, "PUT");
      assert.equal(page.requests[0].headers["X-CSRF-Token"], "test-csrf");
      assert.equal(page.requests[0].payload.action, "version.rename");
      assert.equal(page.requests[0].payload.revision, "a".repeat(64));
      await page.reload();
      assert.equal(page.getVersion().name, "新图片版本");
    }
  }
});

test("空白/超长拒绝，同名不提交，40字符名称允许", async () => {
  const page = harness();
  const before = plain(page.getState());
  await assert.rejects(page.rename("   "), /不能为空/);
  await assert.rejects(page.rename("名".repeat(41)), /40/);
  assert.equal(await page.rename(` ${page.getVersion().name} `), true);
  assert.deepEqual(plain(page.getState()), before);
  assert.equal(page.requests.length, 0);
  assert.equal(page.storage.size, 0);
  assert.equal(await page.rename("名".repeat(40)), true);
});

test("名称按纯文本显示，版本列表转义HTML", async () => {
  const page = harness();
  const name = '<img src=x onerror="x">&';
  assert.equal(await page.rename(name), true);
  assert.equal(page.element("#versionTitle").textContent, name);
  assert.match(page.element("#versionList").innerHTML, /&lt;img/);
  assert.doesNotMatch(page.element("#versionList").innerHTML, /<img src=x/);
});

test("数据库请求失败或会话失效时不修改名称/存储", async () => {
  for (const status of [401, 403, 500]) {
    const page = harness();
    const before = plain(page.getState());
    page.environment.responder = async () => ({ ok: false, status, json: async () => ({ error: "请求被拒绝" }) });
    assert.equal(await page.rename("不能保存"), false);
    assert.deepEqual(plain(page.getState()), before);
    assert.equal(page.storage.size, 0);
    assert.equal(page.element(".app-shell").inert, false);
    if (status === 401) assert.equal(page.environment.redirected, "/login");
  }
});

test("本机偏好存储失败不影响已提交的共享数据库配置", async () => {
  const page = harness();
  page.environment.failStorage = true;
  assert.equal(await page.rename("数据库成功的名称"), true);
  assert.equal(page.getVersion().name, "数据库成功的名称");
  assert.equal(page.storage.size, 0);
  await page.reload();
  assert.equal(page.getVersion().name, "数据库成功的名称");
});

test("取消和Esc均不修改；提交表单后关闭弹窗并同步名称", async () => {
  const page = harness();
  const dialog = page.element("#renameVersionDialog");
  const open = () => page.element("#renameVersionButton").emit("click");
  await open();
  assert.equal(dialog.open, true);
  assert.equal(page.element("#renameVersionName").value, page.getVersion().name);
  page.element("#renameVersionName").value = "丢弃修改";
  await page.element("#cancelRenameVersion").emit("click");
  assert.equal(dialog.open, false);
  await open();
  const event = await dialog.emit("cancel");
  assert.ok(!event.defaultPrevented);
  dialog.close(); // 模拟原生dialog对未阻止的Esc事件的默认行为。
  assert.equal(page.requests.length, 0);
  await open();
  page.element("#renameVersionName").value = "已确认的新名称";
  await page.element("#renameVersionForm").emit("submit");
  assert.equal(dialog.open, false);
  assert.equal(page.getVersion().name, "已确认的新名称");
  assert.equal(page.element("#saveRenameVersion").disabled, false);
});

test("等待服务器时禁止重复保存/取消/Esc，响应后恢复按钮", async () => {
  const page = harness();
  let finish;
  page.environment.responder = () => new Promise(resolve => { finish = resolve; });
  await page.element("#renameVersionButton").emit("click");
  const before = page.getVersion().name;
  page.element("#renameVersionName").value = "单次修改";
  const first = page.element("#renameVersionForm").emit("submit");
  assert.equal(page.element("#saveRenameVersion").disabled, true);
  assert.equal(page.element("#renameVersionName").disabled, true);
  await page.element("#renameVersionForm").emit("submit");
  await page.element("#cancelRenameVersion").emit("click");
  assert.equal((await page.element("#renameVersionDialog").emit("cancel")).defaultPrevented, true);
  assert.equal(page.element("#renameVersionDialog").open, true);
  assert.equal(page.element("#versionTitle").textContent, before);
  assert.equal(page.requests.length, 1);
  finish(page.environment.respond(page.requests[0]));
  await first;
  assert.equal(page.getVersion().name, "单次修改");
  assert.equal(page.element("#renameVersionDialog").open, false);
  assert.equal(page.element("#saveRenameVersion").disabled, false);
});

test("修改冲突重新读取其他用户最新版本，不以旧草稿覆盖", async () => {
  const page = harness();
  page.environment.cloud.revision = "c".repeat(64);
  page.environment.cloud.versions.find(v => v.platform === "amazon" && v.material === "rug").name = "其他用户的名称";
  assert.equal(await page.rename("过时的草稿"), false);
  assert.equal(page.getVersion().name, "其他用户的名称");
  assert.equal(page.revision(), "c".repeat(64));
  assert.equal(page.requests.at(-1).method, undefined);
  assert.equal(page.ready(), true);
});

test("响应丢失时禁止继续覆盖；重新读取服务器确认已提交的结果", async () => {
  const page = harness();
  page.environment.responder = request => { page.environment.respond(request); throw new Error("connection lost"); };
  assert.equal(await page.rename("已提交但响应丢失"), false);
  assert.equal(page.ready(), false);
  assert.equal(page.revision(), "");
  assert.equal(await page.rename("不允许盲重试"), false);
  assert.equal(page.requests.length, 1);
  page.environment.responder = null;
  await page.reload();
  assert.equal(page.getVersion().name, "已提交但响应丢失");
});

test("空数据库只在明确确认后初始化，旧缓存保留且不会自动覆盖", async () => {
  const page = harness();
  const legacy = plain(page.getState());
  legacy.platforms.amazon.materials.rug.versions[0].name = "旧配置名称";
  page.setLegacy(legacy);
  page.storage.set(page.storageKey(), JSON.stringify(legacy));
  page.environment.cloud.versions = [];
  await page.reload();
  assert.equal(page.ready(), false);
  assert.equal(page.requests.length, 1);
  page.environment.confirmed = false;
  await page.initialize(true);
  assert.equal(page.requests.length, 1);
  page.environment.confirmed = true;
  assert.equal(await page.initialize(true), true);
  assert.equal(page.getVersion().name, "旧配置名称");
  assert.deepEqual(JSON.parse(page.storage.get(page.storageKey())), legacy);
  await page.initialize(false);
  assert.equal(page.requests.length, 2);
});

test("读取失败不能初始化或降级到浏览器配置", async () => {
  const page = harness();
  page.environment.responder = async () => ({ ok: false, status: 503, json: async () => ({ error: "数据库不可用" }) });
  await assert.rejects(page.reload(), /数据库不可用/);
  assert.equal(page.ready(), false);
  assert.equal(page.element(".workspace").inert, true);
  await page.initialize(false);
  assert.equal(await page.rename("不能保存"), false);
  assert.equal(page.requests.length, 1);
});

test("排序保存完整规则及source，刷新后保留且不改其他尺寸", async () => {
  const page = harness({ material: "outdoor" });
  const before = plain(page.group().rules);
  const other = plain(page.getVersion().groups[1]);
  await page.move(0, 1);
  assert.equal(page.requests[0].payload.action, "version.reorder");
  await page.reload();
  assert.deepEqual(plain(page.group().rules["主图片 URL"]), before["其他图片 URL1"]);
  assert.deepEqual(plain(page.group().rules["其他图片 URL1"]), before["主图片 URL"]);
  assert.deepEqual(plain(page.getVersion().groups[1]), other);
});

test("版本新增、启停、删除及导入经同一个数据库保存入口", async () => {
  const page = harness();
  const original = plain(page.versions());
  assert.equal(await page.createCopy("第二版", "复制测试"), true);
  assert.equal(page.getVersion().enabled, false);
  assert.equal(page.environment.cloud.versions.length, original.length + 1);
  await page.element("#versionSwitch").emit("click");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.environment.cloud.versions.filter(v => v.platform === "amazon" && v.material === "rug" && v.enabled).length, 1);
  assert.equal(page.getVersion().enabled, true);
  await page.reload();
  assert.equal(page.getVersion().name, "第二版");
  await page.element("#deleteButton").emit("click");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.environment.cloud.versions.length, original.length);
  const imported = plain(page.getState());
  imported.platforms.amazon.materials.rug.versions[0].name = "导入的名称";
  await page.element("#importFile").emit("change", { target: { files: [{ size: 1000, text: async () => JSON.stringify(imported) }], value: "config.json" } });
  await page.reload();
  assert.equal(page.getVersion().name, "导入的名称");
  assert.ok(page.requests.some(r => r.payload?.action === "config.import" && r.method === "PUT"));
});

test("另一浏览器从相同共享快照读取改名和顺序，不依赖旧本机缓存", async () => {
  const first = harness(), second = harness();
  await first.rename("团队共享版");
  await first.move(0, 2);
  second.environment.cloud = plain(first.environment.cloud);
  await second.reload();
  assert.equal(second.getVersion().name, "团队共享版");
  assert.deepEqual(plain(second.group()), plain(first.group()));
  assert.equal(second.storage.size, 0);
});

test("校验失败后原重命名弹窗可修正重试", async () => {
  const page = harness();
  await page.element("#renameVersionButton").emit("click");
  page.element("#renameVersionName").value = "需要重试";
  page.environment.responder = async () => ({ ok: false, status: 400, json: async () => ({ error: "校验失败" }) });
  await page.element("#renameVersionForm").emit("submit");
  assert.equal(page.element("#renameVersionDialog").open, true);
  page.environment.responder = null;
  page.element("#renameVersionName").value = "修正成功";
  await page.element("#renameVersionForm").emit("submit");
  assert.equal(page.getVersion().name, "修正成功");
  assert.equal(page.element("#renameVersionDialog").open, false);
});

test("本机视图null不会阻止云端读取，缺范围快照不能伪装成已同步", async () => {
  const page = harness();
  page.clearView();
  page.storage.set(`${page.storageKey()}:view`, "null");
  await page.reload();
  assert.equal(page.ready(), true);
  page.environment.cloud.versions.pop();
  await assert.rejects(page.reload(), /缺少平台或材质/);
  assert.equal(page.ready(), false);
});

test("自定义规则按首选及备选文件名匹配，忽略封面图前缀差异和大小写", () => {
  const page = harness();
  const withoutPrefix = { id: "1", name: "ABC-5x7客厅.jpg", url: "https://example.invalid/1.jpg" };
  const withPrefix = { id: "2", name: "ABC-封面图2X3门口.JPG", url: "https://example.invalid/2.jpg" };
  const swatch = { id: "3", name: "abc-Swatch.png", url: "https://example.invalid/3.jpg" };
  page.setPreview({ images: [withoutPrefix, withPrefix, swatch], matches: {} });
  assert.equal(page.matched({ primary: "封面图5X7客厅", alternatives: ["5X7客厅"], type: "优先匹配" }).id, "1");
  assert.equal(page.matched({ primary: "封面图2x3门口", alternatives: ["2X3门口"], type: "优先匹配" }).id, "2");
  assert.equal(page.matched({ primary: "SWATCH", alternatives: [], type: "优先匹配" }).id, "3");
  assert.equal(page.matched({ primary: "不存在", alternatives: [], type: "优先匹配" }), null);
});
