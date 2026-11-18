// The header Play/Pause and the replay panel's Play button drive one replay state.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../../observer_ui.html'), 'utf8');

const RUN = {id: 'run1', status: 'complete', started: 1, event_count: 2, initial: {}, shutdown: []};
const EVENTS = ['a', 'b'].map((node_id, i) => ({at: i + 1, kind: 'state', node_id,
  data: {online: true, health: 'healthy', peers: []}}));

const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r)); };

// Run the whole page script against a tiny DOM stand-in with one saved experiment.
async function openPage({holdEvents = false} = {}) {
  const elements = {}, documentListeners = {}, intervals = new Map();
  let nextTimer = 1, releaseEvents = () => {};
  const eventsLoaded = holdEvents ? new Promise(r => { releaseEvents = r; }) : null;
  const element = id => ({id, tagName: 'DIV', children: [], textContent: '', value: '', disabled: false,
    listeners: {},
    append(...c) { this.children.push(...c); }, replaceChildren(...c) { this.children = c; },
    get lastChild() { const self = this; return {remove() { self.children.pop(); }}; },
    addEventListener(type, fn) { this.listeners[type] = fn; }, setAttribute(name, value) { this[name] = value; }, focus() {}});
  const byId = id => elements[id] || (elements[id] = element(id));
  const context = {structuredClone, confirm: () => false,
    setInterval(fn) { intervals.set(nextTimer, fn); return nextTimer++; },
    clearInterval(id) { intervals.delete(id); },
    Option: function (text, value) { this.text = text; this.value = value; },
    document: {getElementById: byId, createElementNS: (_, tag) => element(tag), createElement: tag => element(tag),
      addEventListener(type, fn) { documentListeners[type] = fn; }},
    fetch: async url => {
      if (eventsLoaded && url.includes('/events')) await eventsLoaded;
      const body = url === '/api/experiments' ? [RUN]
        : url.endsWith('/meta') ? RUN
        : url.includes('/events') ? {events: EVENTS, cursor: 2, has_more: false}
        : url.includes('/frame') ? {} : null;
      return {ok: body !== null, json: async () => body};
    }};
  byId('graph').children = [{}];  // <defs> stays first
  byId('speed').value = '1';
  for (const id of ['headerPlay', 'play']) {  // the stand-in does not parse markup, so copy each button's label
    const label = html.match(new RegExp('<button id="' + id + '"[^>]*>([^<]*)</button>'));
    assert.ok(label, id + ' button exists in the markup');
    byId(id).textContent = label[1];
  }
  const script = html.slice(html.indexOf('<script>') + 8, html.indexOf('</script>'));
  vm.runInNewContext(script, context);
  await flush();
  const page = {
    elements, context,
    async releaseEvents() { releaseEvents(); await flush(); },
    labels: () => [elements.headerPlay.textContent, elements.play.textContent],
    disabled: () => [elements.headerPlay.disabled, elements.play.disabled],
    click: id => elements[id].listeners.click({target: elements[id]}),
    // Open a replay by clicking its dashboard row, or go back to the list for ''.
    async choose(id) {
      const target = id ? elements.experimentList.children.find(row => (row.attrs || row)['data-id'] === id)
        : elements.backToList;
      target.listeners.click({target});
      await flush();
    },
    // Press Space; returns whether the page claimed it (so the focused control's own Space action is suppressed).
    // Advance the replay timer, leaving the experiment-list poll alone.
    tick() { for (const fn of [...intervals.values()]) if (fn !== context.refresh) fn(); },
    key(target = {tagName: 'BODY'}) {
      let prevented = false;
      for (const type of ['keydown', 'keyup'])
        documentListeners[type]?.({key: ' ', code: 'Space', target, preventDefault() { prevented = true; }});
      return prevented;
    },
  };
  return page;
}

test('both Play buttons are disabled until a replay is open', async () => {
  const page = await openPage();
  assert.deepEqual(page.disabled(), [true, true]);
  await page.choose('run1');
  assert.deepEqual(page.disabled(), [false, false]);
  await page.choose('');
  assert.deepEqual(page.disabled(), [true, true]);
});

test('toggling the replay from either button updates both labels', async () => {
  const page = await openPage();
  await page.choose('run1');
  assert.deepEqual(page.labels(), ['Play', 'Play']);
  page.click('headerPlay');
  assert.deepEqual(page.labels(), ['Pause', 'Pause']);
  page.click('play');
  assert.deepEqual(page.labels(), ['Play', 'Play']);
  page.click('play');
  assert.deepEqual(page.labels(), ['Pause', 'Pause']);
  page.click('headerPlay');
  assert.deepEqual(page.labels(), ['Play', 'Play']);
});

test('reaching the last frame resets both labels to Play', async () => {
  const page = await openPage();
  await page.choose('run1');
  page.click('headerPlay');
  page.tick(); page.tick();
  assert.deepEqual(page.labels(), ['Pause', 'Pause'], 'still playing on the last event');
  page.tick();
  assert.deepEqual(page.labels(), ['Play', 'Play']);
  assert.equal(page.elements.progress.textContent, '2 / 2 events');
});

test('scrubbing stops the replay and changing speed keeps it playing', async () => {
  const page = await openPage();
  await page.choose('run1');
  page.click('play');
  page.elements.speed.value = '2';
  page.elements.speed.listeners.change({target: page.elements.speed});
  assert.deepEqual(page.labels(), ['Pause', 'Pause']);
  page.elements.scrub.listeners.input({target: {value: '1'}});
  assert.deepEqual(page.labels(), ['Play', 'Play']);
});

test('Space toggles the open replay unless focus is in a text field', async () => {
  const page = await openPage();
  assert.equal(page.key(), false, 'ignored on the dashboard');
  assert.deepEqual(page.labels(), ['Play', 'Play']);
  await page.choose('run1');
  assert.equal(page.key(), true, 'page does not scroll');
  assert.deepEqual(page.labels(), ['Pause', 'Pause']);
  page.key({tagName: 'INPUT', type: 'text'});
  page.key({tagName: 'TEXTAREA'});
  page.key({tagName: 'DIV', isContentEditable: true});
  assert.deepEqual(page.labels(), ['Pause', 'Pause'], 'typing a space is left alone');
  page.key({tagName: 'INPUT', type: 'range'});
  assert.deepEqual(page.labels(), ['Play', 'Play'], 'the scrubber is not a text field');
});

test('Space still toggles the replay after changing speed or cancelling Exit', async () => {
  const page = await openPage();
  await page.choose('run1');
  assert.equal(page.key({tagName: 'SELECT', id: 'speed'}), true, 'the dropdown does not open');
  assert.deepEqual(page.labels(), ['Pause', 'Pause']);
  assert.equal(page.key({tagName: 'BUTTON', id: 'exit'}), true, 'Exit is not pressed');
  assert.deepEqual(page.labels(), ['Play', 'Play']);
});

test('a focused Play button toggles once, through its own click', async () => {
  const page = await openPage();
  await page.choose('run1');
  for (const id of ['headerPlay', 'play'])
    assert.equal(page.key({tagName: 'BUTTON', id}), false, id + ' keeps its native Space click');
  assert.deepEqual(page.labels(), ['Play', 'Play']);
});

test('the Play buttons stay disabled until every event of the replay has loaded', async () => {
  const page = await openPage({holdEvents: true});
  await page.choose('run1');
  assert.deepEqual(page.disabled(), [true, true]);
  page.key();
  page.click('headerPlay');
  page.tick();
  assert.deepEqual(page.labels(), ['Play', 'Play'], 'nothing plays over a half-loaded replay');
  await page.releaseEvents();
  assert.deepEqual(page.disabled(), [false, false]);
  page.click('headerPlay');
  page.tick();
  assert.equal(page.elements.progress.textContent, '1 / 2 events');
});

test('the header button has no fixed accessible name that hides Play/Pause', () => {
  assert.doesNotMatch(html.match(/<button id="headerPlay"[^>]*>/)[0], /aria-label/);
});
