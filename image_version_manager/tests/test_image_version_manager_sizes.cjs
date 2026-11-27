// 只测试页面内的数据模型，不打开浏览器、不连接数据库。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const html = fs.readFileSync(path.join(__dirname, "..", "image_version_manager.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const boundary = script.indexOf("    let state, currentUser");
assert.ok(boundary > 0, "数据模型必须位于浏览器交互代码之前");
const context = vm.createContext({});
vm.runInContext(script.slice(0, boundary) + "\nglobalThis.model = { initialState, migrateState, baseMaterials, slots };", context);
const { initialState, migrateState, baseMaterials, slots } = context.model;
const plain = value => JSON.parse(JSON.stringify(value));
const sizeNames = ["2.5X8", "3X5", "5X7", "6X9", "8X10", "9X12"];
const outdoor = (state, platform = "amazon") => state.platforms[platform].materials.outdoor;
const groupAt = (version, size) => version.groups.find(group => group.sizes[0] === size);

function legacyState() {
  const state = plain(initialState());
  for (const platform of Object.keys(state.platforms)) {
    const material = outdoor(state, platform);
    const version = material.versions[0];
    version.groups = version.groups.filter(group => !["6X9", "9X12"].includes(group.sizes[0]));
    for (const [first, second] of [["5X7", "6X9"], ["8X10", "9X12"]]) {
      const group = groupAt(version, first);
      group.sizes = [first, second];
      group.label = `${first} / ${second}`;
    }
    material.selectedGroupIndex = 3;
  }
  return state;
}

test("三个平台的默认户外垫均有六个独立尺寸及独立缩略图来源", () => {
  const state = initialState();
  assert.equal(baseMaterials.outdoor.hint, "6 类尺寸规则");
  for (const platform of Object.keys(state.platforms)) {
    const groups = outdoor(state, platform).versions[0].groups;
    assert.deepEqual(plain(groups.map(group => group.label)), sizeNames);
    for (const group of groups) {
      assert.deepEqual(plain(group.sizes), [group.label]);
      for (const slot of slots) {
        const rule = group.rules[slot];
        if (rule.primary !== "留空") {
          assert.deepEqual(plain(rule.source), { material: "三明治户外垫", size: group.label, slot });
        }
      }
    }
  }
});

test("旧配置所有平台所有版本都拆分，保留版本信息及选中的原尺寸组", () => {
  const saved = legacyState();
  for (const platform of Object.keys(saved.platforms)) {
    const material = outdoor(saved, platform);
    const copy = plain(material.versions[0]);
    copy.id = "custom-version";
    copy.name = "自定义版本";
    copy.description = "已有说明";
    copy.enabled = true;
    copy.updatedAt = "保留修改时间";
    material.versions[0].enabled = false;
    material.versions.push(copy);
    material.selectedVersionId = copy.id;
  }
  const migrated = migrateState(saved);
  for (const platform of Object.keys(saved.platforms)) {
    const material = outdoor(migrated, platform);
    assert.equal(material.selectedVersionId, "custom-version");
    assert.equal(material.selectedGroupIndex, 4);
    for (const version of material.versions) assert.deepEqual(plain(version.groups.map(group => group.label)), sizeNames);
    assert.equal(material.versions[0].enabled, false);
    const version = material.versions[1];
    assert.equal(version.enabled, true);
    assert.equal(version.name, "自定义版本");
    assert.equal(version.description, "已有说明");
    assert.equal(version.updatedAt, "保留修改时间");
  }
  assert.equal(outdoor(saved).versions[0].groups.length, 4, "迁移不能修改传入的旧对象");
});

test("保留拖动顺序与原来源槽位，新尺寸只更换本组来源尺寸", () => {
  const saved = legacyState();
  const rules = groupAt(outdoor(saved).versions[0], "5X7").rules;
  [rules[slots[0]], rules[slots[2]]] = [rules[slots[2]], rules[slots[0]]];
  const migrated = migrateState(saved);
  for (const size of ["5X7", "6X9"]) {
    const result = groupAt(outdoor(migrated).versions[0], size).rules;
    assert.equal(result[slots[0]].primary, "8X10户外庭院");
    assert.deepEqual(plain(result[slots[0]].source), { material: "三明治户外垫", size, slot: slots[2] });
    assert.equal(result[slots[2]].source.slot, slots[0]);
  }
});

test("两个新尺寸不共享规则对象、候选名称或来源对象", () => {
  for (const state of [initialState(), migrateState(legacyState())]) {
    const version = outdoor(state).versions[0];
    for (const [left, right] of [["5X7", "6X9"], ["8X10", "9X12"]]) {
      const before = plain(groupAt(version, left));
      const changed = groupAt(version, right).rules[slots[5]];
      changed.primary = "独立修改";
      changed.alternatives.push("新的候选名称");
      changed.source.slot = slots[3];
      assert.deepEqual(plain(groupAt(version, left)), before);
    }
  }
});

test("显式跨材质或跨其他尺寸的来源不被重写", () => {
  const saved = legacyState();
  const rules = groupAt(outdoor(saved).versions[0], "5X7").rules;
  rules[slots[0]].source = { material: "仿羊绒厨房垫", size: "全部尺寸", slot: slots[1] };
  rules[slots[1]].source = { material: "三明治户外垫", size: "2.5X8", slot: slots[4] };
  const migrated = migrateState(saved);
  const migratedRules = groupAt(outdoor(migrated).versions[0], "6X9").rules;
  assert.deepEqual(plain(migratedRules[slots[0]].source), rules[slots[0]].source);
  assert.deepEqual(plain(migratedRules[slots[1]].source), rules[slots[1]].source);
});

test("无来源信息的旧配置按规则签名补全，保留已拖动的位置", () => {
  const saved = legacyState();
  for (const material of Object.values(saved.platforms.amazon.materials)) {
    for (const group of material.versions[0].groups) {
      for (const item of Object.values(group.rules)) delete item.source;
    }
  }
  const rules = groupAt(outdoor(saved).versions[0], "8X10").rules;
  [rules[slots[0]], rules[slots[3]]] = [rules[slots[3]], rules[slots[0]]];
  const migrated = migrateState(saved);
  assert.deepEqual(plain(groupAt(outdoor(migrated).versions[0], "9X12").rules[slots[0]].source),
    { material: "三明治户外垫", size: "9X12", slot: slots[3] });
});

test("重新加载或导入已拆分配置不会重复拆分或丢失独立修改", () => {
  const once = migrateState(legacyState());
  groupAt(outdoor(once).versions[0], "6X9").rules[slots[0]].primary = "仅6X9自定义";
  outdoor(once).selectedGroupIndex = 5;
  assert.deepEqual(plain(migrateState(once)), plain(once));
});

test("旧组合尺寸的小写及乘号可识别，输出统一大写", () => {
  const saved = legacyState();
  const group = groupAt(outdoor(saved).versions[0], "5X7");
  group.sizes = ["5 x 7", "6×9"];
  for (const item of Object.values(group.rules)) if (item.source) item.source.size = "5 x 7";
  const result = outdoor(migrateState(saved)).versions[0];
  assert.deepEqual(plain(result.groups.map(group => group.label)), sizeNames);
  assert.equal(groupAt(result, "6X9").rules[slots[0]].source.size, "6X9");
});

test("其他材质配置保持不变，无效选中索引回到首组", () => {
  const saved = legacyState();
  outdoor(saved).selectedGroupIndex = 99;
  const migrated = migrateState(saved);
  assert.equal(outdoor(migrated).selectedGroupIndex, 0);
  for (const platform of Object.keys(saved.platforms)) {
    for (const material of ["rug", "kitchen"]) {
      assert.deepEqual(plain(migrated.platforms[platform].materials[material]), saved.platforms[platform].materials[material]);
    }
  }
});
