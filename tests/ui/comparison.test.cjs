// The dashboard's "Compare selected" button and the comparison view it opens.
const assert = require('node:assert/strict');
const test = require('node:test');
const {html, openPage} = require('./mini_dom.cjs');

// Nine experiments, one more than a comparison holds; the first is named with markup.
const LISTED = Array.from({length: 9}, (_, i) => ({
  id: 'run' + i, name: i === 0 ? 'Ring <b>baseline</b>' : 'Experiment ' + i, topology: 'ring',
  started: 1763460000 - i * 1000, ended: 1763460100 - i * 1000, status: 'completed',
}));
const MANIFEST = {
  kind: 'comparison', analysis_version: 2, slug: 'experiment-1--ring-baseline',
  experiments: [{run_id: 'run1', name: 'Experiment 1'}, {run_id: 'run0', name: 'Ring <b>baseline</b>'}],
  files: ['growth_comparison.pdf', 'growth_comparison.png'],
};

const all = node => [node, ...node.children.flatMap(all)];
const tagged = (node, tag) => all(node).filter(n => n.tagName === tag.toUpperCase());

// A read-only observer, plus POST /api/comparisons answered by `compare(body)`.
function server(compare = () => MANIFEST) {
  return (url, options = {}) => {
    if (url === '/api/comparisons' && options.method === 'POST') return compare(JSON.parse(options.body));
    if (url === '/api/experiments') return LISTED;
    return null;
  };
}

function tick(page, ...ids) {
  for (const id of ids) {
    const box = page.part(page.row(id), 'pick').children[0];
    box.checked = !box.checked;
    page.dispatch(box, 'change');
  }
}

async function compareTwo(page) {
  tick(page, 'run0', 'run1');
  await page.click(page.$('compareSelected'));
}

test('Compare selected is enabled only with 2 to 8 experiments ticked', async () => {
  const page = await openPage(server());
  const button = page.$('compareSelected');
  assert.match(html, /<button id="compareSelected"[^>]*disabled>Compare selected<\/button>/, 'disabled until chosen');
  const enabled = [];
  for (let i = 0; i < 9; i++) {
    enabled.push(button.disabled === false);
    tick(page, 'run' + i);
  }
  enabled.push(button.disabled === false);
  assert.deepEqual(enabled, [false, false, true, true, true, true, true, true, true, false],
    'disabled at 0, 1 and 9 ticked');
  tick(page, 'run8');
  assert.equal(button.disabled, false, 'back to 8');
});

test('the button keeps its state across the 1 s refresh', async () => {
  const page = await openPage(server());
  tick(page, 'run0', 'run1');
  await page.poll();
  assert.equal(page.$('compareSelected').disabled, false);
  tick(page, 'run1');
  await page.poll();
  assert.equal(page.$('compareSelected').disabled, true);
});

test('comparing posts the ticked IDs with the token and opens the comparison view', async () => {
  const page = await openPage(server());
  await compareTwo(page);
  const post = page.requests.find(r => r.method === 'POST');
  assert.equal(post.url, '/api/comparisons');
  assert.equal(post.headers['X-Observer-Token'], '__OBSERVER_TOKEN__');
  assert.deepEqual(JSON.parse(post.body), {experiments: ['run0', 'run1']});
  assert.equal(page.$('dashboard').hidden, true);
  assert.equal(page.$('replayView').hidden, true);
  assert.equal(page.$('comparisonView').hidden, false);
});

test('a spinner shows until the comparison is written', async () => {
  let answer;
  const pending = new Promise(resolve => { answer = resolve; });
  const page = await openPage(server(() => pending));
  await compareTwo(page);
  assert.ok(all(page.$('comparison')).some(n => n.className.split(' ').includes('spinner')));
  answer(MANIFEST);
  await page.flush();
  assert.ok(!all(page.$('comparison')).some(n => n.className.split(' ').includes('spinner')));
});

test('the view shows the chart and offers its PNG and PDF as downloads', async () => {
  const page = await openPage(server());
  await compareTwo(page);
  const view = page.$('comparison');
  const images = tagged(view, 'img');
  assert.deepEqual(images.map(img => img.getAttribute('src')),
    ['/output/comparisons/experiment-1--ring-baseline/growth_comparison.png']);
  assert.equal(images[0].getAttribute('alt'), 'growth comparison');
  const downloads = tagged(view, 'a').filter(a => a.getAttribute('download') !== null);
  assert.deepEqual(downloads.map(a => a.textContent), ['growth_comparison.pdf', 'growth_comparison.png']);
  assert.deepEqual(downloads.map(a => a.getAttribute('href')), [
    '/output/comparisons/experiment-1--ring-baseline/growth_comparison.pdf',
    '/output/comparisons/experiment-1--ring-baseline/growth_comparison.png']);
});

test('the compared experiments are named as text, never parsed as markup', async () => {
  const page = await openPage(server());
  await compareTwo(page);
  const names = tagged(page.$('comparison'), 'li').filter(li => !tagged(li, 'a').length).map(li => li.textContent);
  assert.deepEqual(names, ['Experiment 1', 'Ring <b>baseline</b>']);
  assert.equal(tagged(page.$('comparison'), 'b').length, 0);
});

test('a refused comparison says why', async () => {
  const error = 'a comparison needs 2 to 8 different experiments; 1 chosen';
  const page = await openPage(server(() => ({httpStatus: 400, body: {error}})));
  await compareTwo(page);
  const alert = all(page.$('comparison')).find(n => n.getAttribute('role') === 'alert');
  assert.ok(alert);
  assert.equal(alert.textContent, 'No comparison: ' + error);
  assert.equal(tagged(page.$('comparison'), 'img').length, 0);
});

test('Back returns to the dashboard with the selection kept, and a late answer is dropped', async () => {
  let answer;
  const pending = new Promise(resolve => { answer = resolve; });
  const page = await openPage(server(() => pending));
  await compareTwo(page);
  await page.click(page.$('backFromComparison'));
  assert.equal(page.$('dashboard').hidden, false);
  assert.equal(page.$('comparisonView').hidden, true);
  assert.equal(page.$('compareCount').textContent, '2 selected for comparison');
  assert.equal(page.$('compareSelected').disabled, false);
  answer(MANIFEST);
  await page.flush();
  assert.equal(tagged(page.$('comparison'), 'img').length, 0, 'nothing drawn into a closed view');
});
