// The landing view is a list of every saved experiment; a row opens its replay.
const assert = require('node:assert/strict');
const test = require('node:test');
const {html, openPage} = require('./mini_dom.cjs');

// What GET /api/experiments returns: newest first, as the observer orders it.
const LISTED = [
  {id: 'run2', name: 'Star test', topology: 'star', started: 1763460000, ended: 1763460125, status: 'completed'},
  {id: 'run1', name: 'Ring baseline', topology: 'ring', started: 1763450000, ended: 1763453730, status: 'interrupted'},
];

const meta = item => ({...item, initial: {}, event_count: 0, shutdown: []});

// A read-only observer: the list, each experiment's metadata and an empty event page.
function server(listed = LISTED) {
  return url => {
    const id = decodeURIComponent(url.split('/')[3] || '');
    if (url === '/api/experiments') return listed;
    if (url.endsWith('/meta')) return listed.find(item => item.id === id) ? meta(listed.find(item => item.id === id)) : null;
    if (url.includes('/events')) return {events: [], cursor: 0, has_more: false};
    return null;
  };
}

test('each saved experiment is a row with its name, topology, start, duration and status', async () => {
  const page = await openPage(server());
  assert.deepEqual(page.rows().map(row => row.getAttribute('data-id')), ['run2', 'run1'], 'newest first');
  const star = page.row('run2');
  assert.equal(page.part(star, 'exp-name-text').textContent, 'Star test');
  assert.equal(page.part(star, 'exp-topology').textContent, 'star');
  assert.equal(page.part(star, 'exp-started').textContent, new Date(1763460000 * 1000).toLocaleString());
  assert.equal(page.part(star, 'exp-duration').textContent, '2 min 05 s');
  assert.equal(page.part(star, 'exp-status').textContent, 'completed');
  assert.equal(page.part(page.row('run1'), 'exp-duration').textContent, '1 h 02 min');
  assert.equal(page.part(page.row('run1'), 'exp-status').textContent, 'interrupted');
});

test('clicking a row opens its replay and Back returns to the list', async () => {
  const page = await openPage(server());
  assert.equal(page.$('dashboard').hidden, false);
  assert.equal(page.$('replayView').hidden, true);
  await page.click(page.part(page.row('run1'), 'exp-topology'));
  assert.equal(page.$('dashboard').hidden, true);
  assert.equal(page.$('replayView').hidden, false);
  assert.ok(page.requests.some(r => r.url === '/api/experiments/run1/meta'));
  assert.equal(page.$('renameInput').value, 'Ring baseline');
  assert.equal(page.$('headerPlay').disabled, false);
  await page.click(page.$('backToList'));
  assert.equal(page.$('dashboard').hidden, false);
  assert.equal(page.$('replayView').hidden, true);
  assert.equal(page.$('headerPlay').disabled, true, 'nothing is open to play');
});

test('Enter on a focused row opens it, as a click does', async () => {
  const page = await openPage(server());
  await page.key(page.row('run2'), 'Enter');
  assert.equal(page.$('replayView').hidden, false);
  assert.equal(page.$('renameInput').value, 'Star test');
});

test('ticking a row for comparison does not open it', async () => {
  const page = await openPage(server());
  const box = page.part(page.row('run1'), 'pick').children[0];
  box.checked = true;
  await page.click(box);
  page.dispatch(box, 'change');
  assert.equal(page.$('replayView').hidden, true);
  assert.equal(page.$('compareCount').textContent, '1 selected for comparison');
});

// An observer that also accepts renames: duplicate names are refused with 409, as the real one does.
function renamingServer() {
  const listed = LISTED.map(item => ({...item}));
  const respond = server(listed);
  return (url, options = {}) => {
    if (options.method !== 'POST') return respond(url);
    const id = decodeURIComponent(url.split('/')[3]);
    const {name} = JSON.parse(options.body);
    if (listed.some(item => item.name === name && item.id !== id))
      return {httpStatus: 409, body: {error: 'an experiment is already named ' + name}};
    listed.find(item => item.id === id).name = name;
    return {id, name};
  };
}

async function startRename(page, id) {
  await page.click(page.part(page.row(id), 'exp-rename'));
  return page.part(page.row(id), 'exp-name-edit');
}

test('renaming a row inline saves on Enter', async () => {
  const page = await openPage(renamingServer());
  const input = await startRename(page, 'run1');
  assert.equal(page.$('replayView').hidden, true, 'renaming does not open the replay');
  assert.equal(input.value, 'Ring baseline');
  assert.equal(page.context.document.activeElement, input);
  input.value = 'Ring with firewall';
  await page.key(input, 'Enter');
  const post = page.requests.find(r => r.method === 'POST');
  assert.equal(post.url, '/api/experiments/run1/name');
  assert.equal(post.headers['X-Observer-Token'], '__OBSERVER_TOKEN__');
  assert.deepEqual(JSON.parse(post.body), {name: 'Ring with firewall'});
  assert.equal(page.part(page.row('run1'), 'exp-name-edit'), undefined, 'the editor closes');
  assert.equal(page.part(page.row('run1'), 'exp-name-text').textContent, 'Ring with firewall');
  assert.equal(page.$('replayView').hidden, true);
});

test('a refused rename shows the server error beside the row and keeps the edit', async () => {
  const page = await openPage(renamingServer());
  const input = await startRename(page, 'run1');
  input.value = 'Star test';
  await page.key(input, 'Enter');
  assert.equal(page.part(page.row('run1'), 'exp-error').textContent, 'an experiment is already named Star test');
  assert.equal(page.part(page.row('run1'), 'exp-name-edit'), input, 'still editing');
  assert.equal(input.value, 'Star test');
  assert.equal(page.part(page.row('run2'), 'exp-error').textContent, '', 'other rows are untouched');
  input.value = 'Ring v2';
  await page.key(input, 'Enter');
  assert.equal(page.part(page.row('run1'), 'exp-error').textContent, '', 'the error clears once saved');
  assert.equal(page.part(page.row('run1'), 'exp-name-text').textContent, 'Ring v2');
});

test('Esc cancels a rename without saving', async () => {
  const page = await openPage(renamingServer());
  const input = await startRename(page, 'run2');
  input.value = 'Something else';
  await page.key(input, 'Escape');
  assert.equal(page.requests.filter(r => r.method === 'POST').length, 0);
  assert.equal(page.part(page.row('run2'), 'exp-name-edit'), undefined);
  assert.equal(page.part(page.row('run2'), 'exp-name-text').textContent, 'Star test');
});

test('the comparison selection, a rename in progress and the scroll position survive the 1 s refresh', async () => {
  const listed = LISTED.map(item => ({...item}));
  const page = await openPage(server(listed));
  const box = page.part(page.row('run1'), 'pick').children[0];
  box.checked = true; page.dispatch(box, 'change');
  const input = await startRename(page, 'run2');
  input.value = 'Half-typed';
  page.$('experimentList').scrollTop = 140;

  await page.poll();  // nothing changed on the server
  // A new experiment finishes and an old one is renamed elsewhere: the list must change around the edit.
  listed.unshift({id: 'run3', name: 'Flat test', topology: 'flat', started: 1763470000, ended: 1763470030,
    status: 'completed'});
  listed[2].name = 'Ring renamed elsewhere';
  await page.poll();

  assert.deepEqual(page.rows().map(row => row.getAttribute('data-id')), ['run3', 'run2', 'run1']);
  assert.equal(page.part(page.row('run1'), 'pick').children[0].checked, true);
  assert.equal(page.part(page.row('run3'), 'pick').children[0].checked, false);
  assert.equal(page.$('compareCount').textContent, '1 selected for comparison');
  assert.equal(page.part(page.row('run2'), 'exp-name-edit'), input);
  assert.equal(input.value, 'Half-typed');
  assert.equal(page.context.document.activeElement, input, 'the editor keeps focus');
  assert.equal(page.$('experimentList').scrollTop, 140);
  assert.equal(page.part(page.row('run1'), 'exp-name-text').textContent, 'Ring renamed elsewhere');
});

test('a deleted experiment leaves the list and the comparison selection', async () => {
  const listed = LISTED.map(item => ({...item}));
  const page = await openPage(server(listed));
  const box = page.part(page.row('run1'), 'pick').children[0];
  box.checked = true; page.dispatch(box, 'change');
  listed.pop();
  await page.poll();
  assert.deepEqual(page.rows().map(row => row.getAttribute('data-id')), ['run2']);
  assert.equal(page.$('compareCount').textContent, 'None selected for comparison');
});

test('with no experiments the list says how to run one', async () => {
  const page = await openPage(server([]));
  assert.equal(page.rows().length, 0);
  assert.equal(page.$('experimentList').textContent,
    'No experiments yet. Run one: python3 containment/run_experiment.py');
});

test('names are shown as text, never parsed as markup', async () => {
  const name = '<img src=x onerror="alert(1)">';
  const page = await openPage(server([{...LISTED[0], name}]));
  const text = page.part(page.row('run2'), 'exp-name-text');
  assert.equal(text.textContent, name);
  assert.equal(text.children.length, 0);
  assert.doesNotMatch(html, /innerHTML|outerHTML|insertAdjacentHTML|document\.write/);
});

test('the list collapses at the existing 880px breakpoint', () => {
  const narrow = html.match(/@media\(max-width:880px\)\s*\{([\s\S]*?)\n    \}/);
  assert.ok(narrow, 'one 880px breakpoint');
  assert.match(narrow[1], /\.exp-columns\s*\{\s*display:none/);
  assert.match(narrow[1], /\.exp-row\s*\{\s*grid-template-columns:/);
  assert.equal(html.match(/@media/g).length, 1, 'no second breakpoint');
});

test('deleting the only experiment returns to the list and says what happened there', async () => {
  let listed = [{...LISTED[0]}];
  const respond = server(listed);
  const page = await openPage((url, options = {}) => {
    if (options.method !== 'POST') return url === '/api/experiments' ? listed : respond(url);
    listed = [];
    return {id: 'run2', raw_copies: {removed: [], kept: []}};
  });
  await page.click(page.row('run2'));
  await page.click(page.$('deleteExperiment'));
  assert.equal(page.$('dashboard').hidden, false);
  assert.match(page.$('listStatus').textContent, /Deleted Star test/);
  assert.match(page.$('experimentList').textContent, /No experiments yet/);
});

test('an unreachable observer is reported on the dashboard', async () => {
  const page = await openPage(() => ({httpStatus: 503, body: {}}));
  assert.equal(page.$('listStatus').textContent, 'Observer is unavailable');
});

test('Enter pressed twice sends one rename, and a cancelled rename reports nothing', async () => {
  let release;
  const held = new Promise(r => { release = r; });
  const respond = server();
  const page = await openPage(async (url, options = {}) => {
    if (options.method !== 'POST') return respond(url);
    await held;
    return {httpStatus: 409, body: {error: 'name taken'}};
  });
  const input = await startRename(page, 'run1');
  await page.key(input, 'Enter');
  await page.key(input, 'Enter');
  assert.equal(page.requests.filter(r => r.method === 'POST').length, 1);
  await page.key(input, 'Escape');
  release(); await page.flush();
  assert.equal(page.part(page.row('run1'), 'exp-error').textContent, '', 'no error beside a closed editor');
});

test('Space on a focused row opens it, and Back puts focus back on that row', async () => {
  const page = await openPage(server());
  const row = page.row('run1');
  const event = await page.key(row, ' ');
  assert.equal(event.defaultPrevented, true, 'the page does not scroll');
  assert.equal(page.$('replayView').hidden, false);
  await page.click(page.$('backToList'));
  assert.equal(page.context.document.activeElement, row);
});

test('the list keeps its scroll position while a replay is open, even if rows arrive', async () => {
  const listed = LISTED.map(item => ({...item}));
  const page = await openPage(server(listed));
  page.$('experimentList').scrollTop = 220;
  await page.click(page.row('run1'));
  page.$('experimentList').scrollTop = 0;  // a hidden (display:none) list reports no scroll
  listed.unshift({...LISTED[0], id: 'run3', name: 'Flat test'});
  await page.poll();
  await page.click(page.$('backToList'));
  assert.equal(page.$('experimentList').scrollTop, 220);
});

test('an empty list is not rebuilt on every poll', async () => {
  const page = await openPage(server([]));
  const empty = page.$('experimentList').children[0];
  await page.poll();
  assert.equal(page.$('experimentList').children[0], empty);
});

test('the delete message clears once another experiment is opened', async () => {
  const page = await openPage(server());
  page.$('listStatus').textContent = 'Deleted Old run; its output folder kept.';
  await page.click(page.row('run1'));
  await page.click(page.$('backToList'));
  assert.equal(page.$('listStatus').textContent, '');
});
