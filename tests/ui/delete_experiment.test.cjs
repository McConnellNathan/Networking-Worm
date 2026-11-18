// Delete removes the selected experiment after a confirmation, then selects the next one.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../../observer_ui.html'), 'utf8');

const run = (id, name) => ({id, name, status: 'completed', started: 1, event_count: 0, initial: {}, shutdown: []});

const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r)); };

// Run the page script against a tiny DOM stand-in; `posts` records every POST the page sends.
async function openPage({confirmAnswer = true, deleteStatus = 200} = {}) {
  let listed = [run('run1', 'Ring baseline'), run('run2', 'Star test'), run('run3', 'Flat test')];
  const elements = {}, posts = [], questions = [];
  const element = tag => ({tagName: tag.toUpperCase(), children: [], attrs: {}, textContent: '', value: '',
    disabled: false, hidden: false, listeners: {},
    append(...c) { this.children.push(...c); }, replaceChildren(...c) { this.children = c; },
    prepend(...c) { this.children.unshift(...c); },
    get lastChild() { const self = this; return {remove() { self.children.pop(); }}; },
    contains(node) { return node === this || this.children.includes(node); },
    addEventListener(type, fn) { this.listeners[type] = fn; }, setAttribute(name, value) { this.attrs[name] = value; }, focus() {}});
  const byId = id => elements[id] || (elements[id] = Object.assign(element('div'), {id}));
  byId('exportItems').hidden = true;
  const menu = element('div'); menu.children = [byId('exportMenu'), byId('exportItems')];
  byId('exportMenu').parentElement = menu;
  byId('graph').children = [element('defs')];  // <defs> stays first
  byId('speed').value = '1';
  const context = {structuredClone, setInterval: () => 0, clearInterval() {},
    confirm: question => { questions.push(question); return confirmAnswer; },
    Option: function (text, value) { this.text = text; this.value = value; },
    document: {getElementById: byId, createElementNS: (_, tag) => element(tag),
      createElement: element, addEventListener() {}},
    fetch: async (url, options = {}) => {
      if (options.method === 'POST') {
        posts.push({url, headers: options.headers});
        const id = decodeURIComponent(url.split('/')[3]);
        if (deleteStatus !== 200) return {ok: false, json: async () => ({error: 'experiment not found'})};
        listed = listed.filter(item => item.id !== id);
        return {ok: true, json: async () => ({id, raw_copies: {removed: ['20261118-100000'], kept: []}})};
      }
      const id = url.split('/')[3];
      const body = url.startsWith('/api/experiments?') || url === '/api/experiments' ? listed
        : url.endsWith('/meta') ? listed.find(item => item.id === id)
        : url.includes('/events') ? {events: [], cursor: 0, has_more: false} : null;
      return {ok: Boolean(body), json: async () => body};
    }};
  const script = html.slice(html.indexOf('<script>') + 8, html.indexOf('</script>'));
  vm.runInNewContext(script, context);
  await flush();
  // Open a replay by clicking its dashboard row, or go back to the list for ''.
  const choose = async id => {
    const target = id ? byId('experimentList').children.find(row => row.attrs['data-id'] === id) : byId('backToList');
    target.listeners.click({target});
    await flush();
  };
  // The experiment whose replay is open, by name, or '' while the dashboard shows.
  const openName = () => (byId('replayView').hidden ? '' : byId('renameInput').value);
  const clickDelete = async () => { byId('deleteExperiment').listeners.click(); await flush(); };
  return {elements, posts, questions, choose, clickDelete, openName};
}

test('the Delete button sits beside Rename', () => {
  const form = html.slice(html.indexOf('<form id="renameForm"'), html.indexOf('</form>'));
  assert.match(form, /<button id="deleteExperiment" type="button"[^>]*disabled[^>]*>Delete<\/button>/);
});

test('Delete is disabled until an experiment is selected', async () => {
  const page = await openPage();
  assert.equal(page.elements.deleteExperiment.disabled, true);
  await page.choose('run2');
  assert.equal(page.elements.deleteExperiment.disabled, false);
  await page.choose('');
  assert.equal(page.elements.deleteExperiment.disabled, true);
});

test('declining the confirmation deletes nothing', async () => {
  const page = await openPage({confirmAnswer: false});
  await page.choose('run2');
  await page.clickDelete();
  assert.equal(page.posts.length, 0);
  assert.match(page.questions[0], /Delete "Star test"\?/);
  assert.match(page.questions[0], /output folder is kept/);
});

test('a confirmed delete posts with the token and selects the next experiment', async () => {
  const page = await openPage();
  await page.choose('run2');
  await page.clickDelete();
  assert.deepEqual(page.posts.map(post => post.url), ['/api/experiments/run2/delete']);
  assert.equal(page.posts[0].headers['X-Observer-Token'], '__OBSERVER_TOKEN__');
  assert.equal(page.openName(), 'Flat test');
  assert.ok(!page.elements.experimentList.children.some(row => row.attrs['data-id'] === 'run2'), 'the list is refreshed');
  assert.match(page.elements.status.textContent, /Deleted Star test/);
  assert.match(page.elements.status.textContent, /output folder kept/);
});

test('deleting the last experiment in the list selects the one before it', async () => {
  const page = await openPage();
  await page.choose('run3');
  await page.clickDelete();
  assert.equal(page.openName(), 'Star test');
});

test('a failed delete keeps the selection and says why in the status line', async () => {
  const page = await openPage({deleteStatus: 404});
  await page.choose('run2');
  await page.clickDelete();
  assert.equal(page.openName(), 'Star test');
  assert.match(page.elements.status.textContent, /Not deleted: experiment not found/);
});
