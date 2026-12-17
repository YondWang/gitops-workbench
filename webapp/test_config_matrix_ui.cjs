const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(`${__dirname}/static/app.js`, 'utf8');
const functions = [
  source.slice(source.indexOf('function formValues('), source.indexOf('function operationBody(')),
  source.slice(source.indexOf('function syncConfigMatrixControls('), source.indexOf('function versionPrefixLabel(')),
  source.slice(source.indexOf('function configMatrixLabel('), source.indexOf('function releaseRunStatusText(')),
].join('\n');

function harness() {
  const timers = [];
  const windowListeners = {};
  function classList() {
    const classes = new Set();
    return { toggle(name, on) { on ? classes.add(name) : classes.delete(name); }, contains(name) { return classes.has(name); } };
  }
  const forms = ['manualReleaseForm', 'scheduleForm', 'hotfixReleaseForm'].map((id) => {
    const listeners = {};
    const input = { name: 'config_ref', value: 'release', disabled: false, required: false };
    const single = { hidden: false, classList: classList(), querySelectorAll() { return [input]; } };
    const matrix = { hidden: false, disabled: false, classList: classList() };
    const choices = ['SIMBOT_R6_A:360', 'SIMBOT_R6_B:360s'].map((value) => ({ name: 'config_matrix', value, checked: true }));
    const toggle = { name: 'config_matrix_enabled', checked: false, listeners: {},
      closest() { return form; }, addEventListener(name, fn) { this.listeners[name] = fn; } };
    const form = { id, matrix, single, input, choices, toggle, listeners,
      elements: { config_matrix_enabled: toggle, config_ref: input },
      addEventListener(name, fn) { listeners[name] = fn; },
      querySelector(selector) { return { '[data-config-matrix]': matrix, '[data-config-single]': single }[selector]; },
      querySelectorAll(selector) {
        return {
          '[data-config-matrix-toggle]': [toggle], 'select[multiple]': [],
          'input[type="checkbox"]': [toggle, ...choices],
          'input[name="config_matrix"]': choices, 'input[name="repository_ids"]': [],
        }[selector] || [];
      },
    };
    return form;
  });
  class FormData {
    constructor(form) {
      this.values = [];
      if (!form.input.disabled) this.values.push(['config_ref', form.input.value]);
      if (form.toggle.checked) this.values.push(['config_matrix_enabled', 'on']);
      if (!form.matrix.disabled) form.choices.filter((x) => x.checked).forEach((x) => this.values.push([x.name, x.value]));
    }
    entries() { return this.values.values(); }
  }
  const context = vm.createContext({ FormData,
    document: { querySelectorAll() { return forms.map((form) => form.toggle); } },
    window: { addEventListener(name, fn) { windowListeners[name] = fn; } },
    syncSimPackageControls() {}, setTimeout(fn) { timers.push(fn); },
  });
  vm.runInContext(functions, context);
  return { context, forms, timers, windowListeners };
}

// This runs without any API responses: local control state must be ready immediately.
test('initialization hides and disables every unchecked matrix before network loading', () => {
  const h = harness();
  h.context.initializeConfigMatrixControls();
  for (const form of h.forms) {
    assert.equal(form.matrix.hidden, true);
    assert.equal(form.matrix.disabled, true);
    assert.equal(form.matrix.classList.contains('hidden'), true);
    assert.equal(form.single.hidden, false);
    assert.equal(form.input.required, true);
    assert.equal(form.input.disabled, false);
  }
});

test('an unchecked toggle submits only the single branch even if hidden choices remain checked', () => {
  const h = harness();
  for (const form of h.forms) {
    const body = JSON.parse(JSON.stringify(h.context.formValues(form)));
    assert.equal(body.config_matrix_enabled, false);
    assert.deepEqual(body.config_matrix, []);
    assert.equal(body.config_ref, 'release');
    assert.ok(form.choices.every((choice) => choice.checked));
    assert.equal(form.matrix.hidden, true);
  }
});

test('toggling back and forth disables inactive fields and preserves matrix choices', () => {
  const h = harness();
  h.context.initializeConfigMatrixControls();
  const form = h.forms[0];
  form.choices[1].checked = false;
  form.toggle.checked = true;
  form.toggle.listeners.input();
  assert.equal(form.matrix.hidden, false);
  assert.equal(form.matrix.disabled, false);
  assert.equal(form.single.hidden, true);
  assert.equal(form.input.disabled, true);
  assert.equal(form.input.required, false);
  const body = JSON.parse(JSON.stringify(h.context.formValues(form)));
  assert.equal(body.config_ref, undefined);
  assert.equal(body.config_matrix_enabled, true);
  assert.deepEqual(body.config_matrix, [
    { config_ref: 'SIMBOT_R6_A', label: '360', enabled: true },
    { config_ref: 'SIMBOT_R6_B', label: '360s', enabled: false },
  ]);
  form.toggle.checked = false;
  form.toggle.listeners.change();
  assert.equal(form.matrix.hidden, true);
  assert.equal(form.input.disabled, false);
  assert.equal(form.choices[1].checked, false);
  assert.equal(h.forms[1].matrix.hidden, true);
});

test('form reset synchronizes after browser defaults are restored', () => {
  const h = harness();
  h.context.initializeConfigMatrixControls();
  const form = h.forms[0];
  form.toggle.checked = true;
  form.toggle.listeners.change();
  form.listeners.reset();
  form.toggle.checked = false;
  h.timers.forEach((fn) => fn());
  assert.equal(form.matrix.hidden, true);
  assert.equal(form.matrix.disabled, true);
  assert.equal(form.input.required, true);
});

test('pageshow synchronizes restored checkbox state', () => {
  const h = harness();
  h.context.initializeConfigMatrixControls();
  const form = h.forms[0];
  form.toggle.checked = true;
  h.windowListeners.pageshow();
  assert.equal(form.matrix.hidden, false);
  form.toggle.checked = false;
  h.windowListeners.pageshow();
  assert.equal(form.matrix.hidden, true);
});

test('single-mode task summaries ignore stored dual-matrix options', () => {
  const h = harness();
  const task = { config_matrix_enabled: false, config_ref: 'release', config_matrix: [
    { config_ref: 'SIMBOT_R6_A', label: '360' }, { config_ref: 'SIMBOT_R6_B', label: '360s' },
  ] };
  assert.equal(h.context.configMatrixLabel(task), 'release');
  assert.equal(h.context.configMatrixLabel({ ...task, config_ref: '' }), '请选择单配置分支');
});

test('release markup starts unchecked with hidden disabled matrices', () => {
  const html = fs.readFileSync(`${__dirname}/static/index.html`, 'utf8');
  for (const id of ['manualReleaseForm', 'scheduleForm', 'hotfixReleaseForm']) {
    const form = html.match(new RegExp(`<form id="${id}"[^>]*>([\\s\\S]*?)</form>`))[1];
    const toggle = form.match(/<input[^>]*name="config_matrix_enabled"[^>]*>/)[0];
    const matrix = form.match(/<fieldset[^>]*data-config-matrix[^>]*>/)[0];
    assert.doesNotMatch(toggle, /\bchecked\b/);
    assert.match(matrix, /\bhidden\b/);
    assert.match(matrix, /\bdisabled\b/);
  }
});
