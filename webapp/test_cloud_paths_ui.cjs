const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function harness() {
  const source = fs.readFileSync(`${__dirname}/static/app.js`, 'utf8');
  const functions = source.slice(source.indexOf('function cloudDefault('), source.indexOf('function renderCloudPathSettings('));
  const listeners = new Map();
  const elements = {
    '[name="cloud_category"]': { value: '车机/CI自动构建' },
    '[name="cloud_path_template"]': {
      value: '', validity: '', selectionStart: 0, selectionEnd: 0,
      setCustomValidity(value) { this.validity = value; },
      setRangeText(value, start, end) { this.value = this.value.slice(0, start) + value + this.value.slice(end); },
      focus() {}, dispatchEvent() {},
    },
    '[data-cloud-preset]': { value: '', innerHTML: '', validity: '', setCustomValidity(value) { this.validity = value; }, addEventListener(name, fn) { listeners.set(`preset:${name}`, fn); } },
    '[data-cloud-preview]': {}, '[data-cloud-status]': {},
  };
  const form = { dataset: {}, elements: { source_ref: { value: 'release' } },
    addEventListener(name, fn) { listeners.set(`form:${name}`, fn); },
    querySelectorAll() { return [editor]; } };
  const editor = { dataset: { cloudKind: 'release' },
    querySelector(selector) { assert.ok(elements[selector], selector); return elements[selector]; },
    closest() { return form; }, classList: { add() {}, remove() {} },
    addEventListener(name, fn) { listeners.set(`editor:${name}`, fn); } };
  const requests = [];
  const state = { session: { role: 'admin' }, config: {
    package_cloud_categories: ['车机/CI自动构建'], default_package_cloud_category: '车机/CI自动构建',
    cloud_path_presets: [{ name: '项目A', template: '项目A/{version}', is_default: true }],
  } };
  const context = vm.createContext({ state, escapeHtml: String, setTimeout, clearTimeout, Event,
    document: { querySelectorAll() { return [editor]; } },
    postJson(path, payload) { return new Promise((resolve) => requests.push({ path, payload, resolve })); },
  });
  vm.runInContext(functions, context);
  return { context, editor, elements, form, listeners, requests, state };
}

test('initialization and refresh preserve a saved task rule', () => {
  const h = harness();
  const input = h.elements['[name="cloud_path_template"]'];
  input.value = '项目B/自定义/{version}';
  h.context.initializeCloudEditors();
  h.context.initializeCloudEditors();
  assert.equal(input.value, '项目B/自定义/{version}');
  assert.equal(h.elements['[data-cloud-preset]'].value, 'saved');
  assert.match(h.elements['[data-cloud-preset]'].innerHTML, /当前已保存规则/);
});

test('a late invalid preview cannot overwrite the current valid preview', async () => {
  const h = harness();
  const input = h.elements['[name="cloud_path_template"]'];
  input.value = '../bad';
  const first = h.context.updateCloudPreview(h.editor);
  input.value = '项目A/{version}';
  const second = h.context.updateCloudPreview(h.editor);
  h.requests[1].resolve({ ok: true, cloud_dir: '/public/Versions/项目A/V1', provisional: false });
  await second;
  h.requests[0].resolve({ ok: false, error: '目录越界' });
  await first;
  assert.equal(h.elements['[data-cloud-preset]'].validity, '');
  assert.equal(h.elements['[data-cloud-preview]'].textContent, '/public/Versions/项目A/V1');
});

test('changing branches does not reuse a version calculated for an earlier branch', async () => {
  const h = harness();
  h.elements['[name="cloud_path_template"]'].value = '项目A/{version}';
  h.context.setCloudVersion(h.form, 'V1', 'release');
  assert.equal(h.requests[0].payload.version, 'V1');
  h.form.elements.source_ref.value = 'hotfix/1.0_fix';
  h.context.updateCloudPreview(h.editor);
  assert.equal(h.requests[1].payload.version, '');
  assert.equal(h.requests[1].payload.branch, 'hotfix/1.0_fix');
});

test('all package modules initialize from the one configured default rule', () => {
  for (const kind of ['release', 'feature']) {
    const h = harness();
    h.editor.dataset.cloudKind = kind;
    h.context.initializeCloudEditors();
    assert.equal(h.elements['[name="cloud_path_template"]'].value, '项目A/{version}');
    assert.equal(h.elements['[data-cloud-preset]'].value, '0');
  }
});

test('a saved task path stays selected after the global default changes', () => {
  const h = harness();
  h.elements['[name="cloud_path_template"]'].value = '历史/{version}';
  h.context.initializeCloudEditors();
  h.state.config.cloud_path_presets = [{ name: '新默认', template: '新/{version}', is_default: true }];
  h.context.initializeCloudEditors();
  assert.equal(h.elements['[name="cloud_path_template"]'].value, '历史/{version}');
  assert.equal(h.elements['[data-cloud-preset]'].value, 'saved');
  assert.match(h.elements['[data-cloud-preset]'].innerHTML, /当前已保存规则/);
});

test('refreshing the default updates untouched forms but preserves an explicitly selected rule', () => {
  for (const explicit of [false, true]) {
    const h = harness();
    h.state.config.cloud_path_presets.push({ name: '特选', template: '特选/{version}', is_default: false });
    h.context.initializeCloudEditors();
    if (explicit) {
      h.elements['[data-cloud-preset]'].value = '1';
      h.listeners.get('preset:change')();
    }
    h.state.config.cloud_path_presets[0] = { name: '新默认', template: '新/{version}', is_default: true };
    h.context.initializeCloudEditors();
    assert.equal(h.elements['[name="cloud_path_template"]'].value, explicit ? '特选/{version}' : '新/{version}');
  }
});

test('new schedules use the shared default and existing schedules keep their saved rule', () => {
  const h = harness();
  const source = fs.readFileSync(`${__dirname}/static/app.js`, 'utf8');
  h.form.querySelector = () => h.editor;
  h.form.elements.daily_time = { value: '' };
  h.form.querySelectorAll = () => [];
  Object.assign(h.context, {
    $: () => h.form,
    renderConfigBranchOptions() {}, renderSchedulePreviewFromForm() {},
    syncConfigMatrixControls() {}, syncSimPackageControls() {},
    timeFromCron: () => '16:00',
  });
  vm.runInContext(source.slice(source.indexOf('function fillScheduleForm('), source.indexOf('function scheduleFormBody(')), h.context);
  h.context.fillScheduleForm();
  assert.equal(h.elements['[name="cloud_path_template"]'].value, '项目A/{version}');
  assert.equal(h.editor.dataset.cloudUsesDefault, '1');
  h.context.fillScheduleForm({ cloud_path_template: '历史/{version}' });
  assert.equal(h.elements['[name="cloud_path_template"]'].value, '历史/{version}');
  assert.equal(h.editor.dataset.cloudUsesDefault, '0');
  h.context.fillScheduleForm({ cloud_category: '原分类' });
  assert.equal(h.elements['[name="cloud_path_template"]'].value, '{date}_{version}/原分类');
});

test('rerun forms retain the option to inherit the original directory', () => {
  const h = harness();
  h.editor.dataset.cloudKind = 'inherit';
  h.context.initializeCloudEditors();
  const select = h.elements['[data-cloud-preset]'];
  assert.match(select.innerHTML, /沿用原运行目录/);
  assert.equal(h.elements['[name="cloud_path_template"]'].value, '');
  select.value = '0';
  h.listeners.get('preset:change')();
  assert.equal(h.elements['[name="cloud_path_template"]'].value, '项目A/{version}');
  select.value = 'default';
  h.listeners.get('preset:change')();
  assert.equal(h.elements['[name="cloud_path_template"]'].value, '');
});
