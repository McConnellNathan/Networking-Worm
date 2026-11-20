// The replay view's Analysis panel: the experiment's figures, summary table and LaTeX downloads.
const assert = require('node:assert/strict');
const test = require('node:test');
const {html, openPage} = require('./mini_dom.cjs');

const LISTED = [
  {id: 'run2', name: 'Star test', topology: 'star', started: 1763460000, ended: 1763460125, status: 'completed'},
  {id: 'run1', name: 'Ring <b>baseline</b>', topology: 'ring', started: 1763450000, ended: 1763453730, status: 'completed'},
];
const MANIFEST = {
  run_id: 'run1', name: 'Ring <b>baseline</b>', slug: 'ring-baseline',
  files: ['topology.pdf', 'topology.png', 'infection_curve.pdf', 'infection_curve.png',
    'summary.tex', 'summary.json', 'summary.html'],
};
const SUMMARY = {columns: ['Metric', 'Value'],
  rows: [['Experiment name', 'Ring <b>baseline</b>'], ['Nodes', '4']], metrics: {nodes: 4}};

const GROWTH_MANIFEST = {...MANIFEST, files: [...MANIFEST.files,
  'growth_models.pdf', 'growth_models.png', 'growth_models.tex', 'growth_models.json', 'growth_models.html']};
const GROWTH = {columns: ['Model', 'Status', 'Equation', 'R²', 'Adjusted R²'],
  rows: [['Linear', 'fitted (best fit)', 'I = 0.5τ + 1', '0.9900', '0.9850'],
    ['Quadratic', 'not fitted: needs ≥ 5 infections', '<img src=x onerror=alert(1)>', '—', '—']],
  metrics: {}};

// A read-only observer; `analysis(id)` answers GET /api/experiments/<id>/analysis.
function server(analysis) {
  return url => {
    const id = decodeURIComponent(url.split('/')[3] || '');
    if (url === '/api/experiments') return LISTED;
    if (url.endsWith('/meta')) return {...LISTED.find(item => item.id === id), initial: {}, event_count: 0, shutdown: []};
    if (url.includes('/events')) return {events: [], cursor: 0, has_more: false};
    if (url.endsWith('/analysis')) return analysis(id);
    if (url === '/output/ring-baseline/summary.json') return SUMMARY;
    if (url === '/output/ring-baseline/growth_models.json') return GROWTH;
    return null;
  };
}

// Every node under `node`, depth first.
const all = node => [node, ...node.children.flatMap(all)];
const tagged = (node, tag) => all(node).filter(n => n.tagName === tag.toUpperCase());
const open = async (page, id) => page.click(page.part(page.row(id), 'exp-topology'));

test('the replay view has an Analysis panel', () => {
  assert.match(html, /<h2>Analysis<\/h2>/);
  assert.match(html, /id="analysis"/);
});

test('opening an experiment asks for its analysis and shows a spinner until it answers', async () => {
  let answer;
  const pending = new Promise(resolve => { answer = resolve; });
  const page = await openPage(server(() => pending));
  await open(page, 'run1');
  assert.ok(page.requests.some(r => r.url === '/api/experiments/run1/analysis' && r.method === 'GET'));
  const spinner = all(page.$('analysis')).find(n => n.className.split(' ').includes('spinner'));
  assert.ok(spinner, 'a spinner shows while the output is generated');
  assert.match(page.$('analysis').textContent, /Generating analysis/);
  answer(MANIFEST);
  await page.flush();
  assert.ok(!all(page.$('analysis')).some(n => n.className.split(' ').includes('spinner')));
});

test('figures show as images from the output folder', async () => {
  const page = await openPage(server(() => MANIFEST));
  await open(page, 'run1');
  const images = tagged(page.$('analysis'), 'img');
  assert.deepEqual(images.map(img => img.getAttribute('src')),
    ['/output/ring-baseline/topology.png', '/output/ring-baseline/infection_curve.png']);
  assert.deepEqual(images.map(img => img.getAttribute('alt')), ['topology', 'infection curve']);
});

test('the summary table is built from its rows, every value as text', async () => {
  const page = await openPage(server(() => MANIFEST));
  await open(page, 'run1');
  const table = tagged(page.$('analysis'), 'table')[0];
  assert.ok(table, 'a summary table');
  assert.deepEqual(tagged(table, 'th').map(th => th.textContent),
    ['Metric', 'Value', 'Experiment name', 'Nodes']);
  assert.deepEqual(tagged(table, 'td').map(td => td.textContent), ['Ring <b>baseline</b>', '4']);
});

test('the PDF and LaTeX files are download links', async () => {
  const page = await openPage(server(() => MANIFEST));
  await open(page, 'run1');
  const links = tagged(page.$('analysis'), 'a');
  const downloads = links.filter(a => a.getAttribute('download') !== null);
  assert.deepEqual(downloads.map(a => a.getAttribute('href')), [
    '/output/ring-baseline/topology.pdf', '/output/ring-baseline/infection_curve.pdf',
    '/output/ring-baseline/summary.tex']);
  assert.deepEqual(downloads.map(a => a.textContent), ['topology.pdf', 'infection_curve.pdf', 'summary.tex']);
});

test('a missing matplotlib is said plainly, with how to install it', async () => {
  const error = 'matplotlib is not installed; install it with: python3 -m pip install --user matplotlib';
  const page = await openPage(server(() => ({httpStatus: 503, body: {error}})));
  await open(page, 'run1');
  const alert = all(page.$('analysis')).find(n => n.getAttribute('role') === 'alert');
  assert.ok(alert, 'the error is announced');
  assert.equal(alert.textContent, 'No analysis: ' + error);
  assert.equal(tagged(page.$('analysis'), 'img').length, 0);
});

test('an answer for an experiment no longer open is dropped', async () => {
  let answer;
  const slow = new Promise(resolve => { answer = resolve; });
  const page = await openPage(server(id => id === 'run1' ? slow : {...MANIFEST, run_id: 'run2', slug: 'star', files: ['traffic.png']}));
  await open(page, 'run1');
  await page.click(page.$('backToList'));
  await open(page, 'run2');
  answer(MANIFEST);
  await page.flush();
  assert.deepEqual(tagged(page.$('analysis'), 'img').map(img => img.getAttribute('src')), ['/output/star/traffic.png']);
});

test('going back to the list empties the panel', async () => {
  const page = await openPage(server(() => MANIFEST));
  await open(page, 'run1');
  await page.click(page.$('backToList'));
  assert.equal(page.$('analysis').children.length, 0);
});

test('the growth model table follows the summary table, every value as text', async () => {
  const page = await openPage(server(() => GROWTH_MANIFEST));
  await open(page, 'run1');
  const panel = page.$('analysis');
  const tables = tagged(panel, 'table');
  assert.equal(tables.length, 2, 'the summary table, then the growth model table');
  assert.deepEqual(panel.children.slice(0, 2), tables);
  const growth = tables[1];
  assert.deepEqual(tagged(growth, 'th').map(th => th.textContent),
    ['Model', 'Status', 'Equation', 'R²', 'Adjusted R²', 'Linear', 'Quadratic']);
  assert.deepEqual(tagged(growth, 'td').map(td => td.textContent), [
    'fitted (best fit)', 'I = 0.5τ + 1', '0.9900', '0.9850',
    'not fitted: needs ≥ 5 infections', '<img src=x onerror=alert(1)>', '—', '—']);
  assert.equal(tagged(growth, 'img').length, 0, 'markup in a value stays text');
});

test('the growth models figure and its PDF and LaTeX files appear with the others', async () => {
  const page = await openPage(server(() => GROWTH_MANIFEST));
  await open(page, 'run1');
  const images = tagged(page.$('analysis'), 'img');
  assert.deepEqual(images.map(img => img.getAttribute('alt')), ['topology', 'infection curve', 'growth models']);
  const downloads = tagged(page.$('analysis'), 'a').filter(a => a.getAttribute('download') !== null);
  assert.deepEqual(downloads.map(a => a.textContent).slice(-2), ['growth_models.pdf', 'growth_models.tex']);
});

test('without a growth model table the panel shows only the summary table', async () => {
  const page = await openPage(server(() => MANIFEST));
  await open(page, 'run1');
  assert.equal(tagged(page.$('analysis'), 'table').length, 1);
  assert.ok(!page.requests.some(r => r.url.endsWith('growth_models.json')));
});
