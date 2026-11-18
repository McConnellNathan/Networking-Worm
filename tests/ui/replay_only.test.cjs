// The observer UI only replays saved experiments; experiments run unattended.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../../observer_ui.html'), 'utf8');

function extract(name) {
  const start = html.indexOf('function ' + name + '(');
  assert.ok(start >= 0, name + ' is defined');
  const end = html.indexOf('\n    }\n', start) + '\n    }'.length;
  return vm.runInNewContext(html.slice(start, end) + '\n' + name + ';');
}

test('no live view or experiment start/end controls remain', () => {
  for (const removed of ['/api/state', '/api/activity', 'id="start"', 'id="end"', 'Live network',
    'refreshActivity']) {
    assert.ok(!html.includes(removed), removed + ' should be gone');
  }
  assert.ok(html.includes('id="exit"'), 'Exit stays');
  assert.ok(html.includes("fetch('/api/experiments'"), 'experiment list is still polled');
});

test('with no experiments the prompt is an empty-state message', () => {
  const replayPrompt = extract('replayPrompt');
  const message = replayPrompt(0);
  assert.match(message, /no experiments/i);
  assert.doesNotMatch(message, /live/i);
});

test('with saved experiments the prompt asks for one to replay', () => {
  const replayPrompt = extract('replayPrompt');
  assert.match(replayPrompt(2), /choose an experiment/i);
});

// Run the whole page script against a tiny DOM stand-in, with the server's list empty.
async function loadPage(experiments) {
  const elements = {};
  const element = id => ({id, children: [], textContent: '', value: '', disabled: false,
    append(...c) { this.children.push(...c); }, replaceChildren(...c) { this.children = c; },
    get lastChild() { const self = this; return {remove() { self.children.pop(); }}; },
    addEventListener() {}, setAttribute(name, value) { this[name] = value; }});
  const requests = [];
  const context = {structuredClone, setInterval() {}, clearInterval() {}, confirm: () => false,
    Option: function (text, value) { this.text = text; this.value = value; },
    document: {getElementById: id => elements[id] || (elements[id] = element(id)),
      createElementNS: (_, tag) => element(tag), createElement: tag => element(tag), addEventListener() {}},
    fetch: async url => { requests.push(url); return {ok: true, json: async () => experiments}; }};
  elements.graph = element('graph'); elements.graph.children = [{}];  // <defs> stays first
  const script = html.slice(html.indexOf('<script>') + 8, html.indexOf('</script>'));
  vm.runInNewContext(script, context);
  await new Promise(resolve => setImmediate(resolve));
  return {elements, requests};
}

test('an empty experiment list shows the empty state instead of a graph', async () => {
  const {elements, requests} = await loadPage([]);
  assert.deepEqual(requests, ['/api/experiments']);
  assert.match(elements.status.textContent, /no experiments yet/i);
  const graph = elements.graph.children.slice(1);
  assert.equal(graph.length, 1, 'only the empty-state label is drawn');
  assert.match(graph[0].textContent, /no experiments yet/i);
  assert.match(elements.experimentList.children[0].textContent, /run one: python3 containment\/run_experiment\.py/i);
});
