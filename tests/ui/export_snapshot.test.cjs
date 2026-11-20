// Export ▾ → Snapshot saves the graph on screen, as PNG then PDF, into the experiment's own output folder.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../../observer_ui.html'), 'utf8');

const RUN = {id: 'run1', name: 'Ring baseline', status: 'completed', started: 1, event_count: 2, initial: {}, shutdown: []};
const EVENTS = ['a', 'b'].map((node_id, i) => ({at: i + 1, kind: 'state', node_id,
  data: {online: true, health: 'healthy', peers: []}}));

const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r)); };

// Run the page script against a tiny DOM stand-in; `posts` records every POST the page sends.
async function openPage({snapshotStatus = 200, pdfStatus = snapshotStatus, pngFails = false} = {}) {
  const elements = {}, documentListeners = {}, posts = [], clones = [];
  const element = tag => ({tagName: tag.toUpperCase(), children: [], attrs: {}, textContent: '', value: '',
    disabled: false, hidden: false, listeners: {},
    append(...c) { this.children.push(...c); }, replaceChildren(...c) { this.children = c; },
    prepend(...c) { this.children.unshift(...c); },
    get lastChild() { const self = this; return {remove() { self.children.pop(); }}; },
    cloneNode() { const copy = element(tag); copy.children = [...this.children]; clones.push(copy); return copy; },
    contains(node) { return node === this || this.children.includes(node); },
    addEventListener(type, fn) { this.listeners[type] = fn; }, setAttribute(name, value) { this.attrs[name] = value; }, focus() {}});
  const byId = id => elements[id] || (elements[id] = Object.assign(element('div'), {id}));
  byId('exportItems').hidden = true;
  const menu = element('div'); menu.children = [byId('exportMenu'), byId('exportItems')];
  byId('exportMenu').parentElement = menu;
  byId('graph').children = [element('defs')];  // <defs> stays first
  byId('speed').value = '1';
  const context = {structuredClone, confirm: () => false, setInterval: () => 0, clearInterval() {},
    Option: function (text, value) { this.text = text; this.value = value; },
    XMLSerializer: function () { this.serializeToString = node => '<svg>' + node.children.length + '</svg>'; },
    Blob, CompressionStream, Response, TextEncoder,
    URL: {createObjectURL: () => 'blob:svg', revokeObjectURL() {}},
    Image: function () { setImmediate(() => (pngFails ? this.onerror() : this.onload())); },
    document: {getElementById: byId, createElementNS: (_, tag) => element(tag),
      createElement: tag => tag === 'canvas'
        ? {width: 2000, height: 1000,
           getContext: () => ({drawImage() {}, getImageData: (x, y, w, h) => ({data: new Uint8ClampedArray(w * h * 4).fill(200)})}),
           toBlob: done => done({png: true})} : element(tag),
      addEventListener(type, fn) { documentListeners[type] = fn; }},
    fetch: async (url, options = {}) => {
      if (options.method === 'POST') {
        posts.push({url, headers: options.headers, body: options.body});
        const format = url.match(/format=(\w+)/)[1];
        const status = format === 'pdf' ? pdfStatus : snapshotStatus;
        const body = status === 200
          ? {id: 'run1', name: RUN.name, path: 'ring-baseline/snapshot-event-00001.' + format}
          : {error: 'another experiment\'s name also gives the output folder; rename one of them first'};
        return {ok: status === 200, json: async () => body};
      }
      const body = url === '/api/experiments' ? [RUN]
        : url.endsWith('/meta') ? RUN
        : url.includes('/events') ? {events: EVENTS, cursor: 2, has_more: false}
        : url.includes('/frame') ? {a: EVENTS[0].data} : null;
      return {ok: body !== null, json: async () => body};
    }};
  const script = html.slice(html.indexOf('<script>') + 8, html.indexOf('</script>'));
  vm.runInNewContext(script, context);
  await flush();
  return {
    elements, posts, clones, documentListeners,
    // Open a replay by clicking its dashboard row, or go back to the list for ''.
    async choose(id) {
      const target = id ? elements.experimentList.children.find(row => (row.attrs || row)['data-id'] === id)
        : elements.backToList;
      target.listeners.click({target});
      await flush();
    },
    async scrub(to) { await elements.scrub.listeners.input({target: {value: String(to)}}); await flush(); },
    async exportSnapshot() {
      elements.exportMenu.listeners.click({target: elements.exportMenu});
      elements.exportSnapshot.listeners.click({target: elements.exportSnapshot});
      // PDF compression is a real stream, so wait for the export to finish rather than a fixed number of ticks.
      for (let i = 0; i < 500 && elements.status.textContent === 'Exporting snapshot…'; i++) {
        await new Promise(r => setTimeout(r, 10));
      }
      await flush();
    },
  };
}

test('the markup has an Export menu with a Snapshot item', () => {
  assert.match(html, /<button id="exportMenu"[^>]*disabled>Export ▾<\/button>/);
  assert.match(html, /<button id="exportSnapshot"[^>]*>Snapshot \(PNG \+ PDF\)<\/button>/);
});

test('Export is disabled until a replay is open', async () => {
  const page = await openPage();
  assert.equal(page.elements.exportMenu.disabled, true);
  await page.choose('run1');
  assert.equal(page.elements.exportMenu.disabled, false);
  await page.choose('');
  assert.equal(page.elements.exportMenu.disabled, true);
});

test('Snapshot posts the moment on screen as PNG then PDF, with the token', async () => {
  const page = await openPage();
  await page.choose('run1');
  await page.scrub(1);
  await page.exportSnapshot();
  assert.deepEqual(page.posts.map(p => p.url), [
    '/api/experiments/run1/snapshot?event=1&format=png',
    '/api/experiments/run1/snapshot?event=1&format=pdf']);
  assert.ok(page.posts.every(p => p.headers['X-Observer-Token'] === '__OBSERVER_TOKEN__'));
  assert.deepEqual(page.posts[0].body, {png: true});
  assert.deepEqual(page.posts.map(p => p.headers['Content-Type']), ['image/png', 'application/pdf']);
  assert.equal(page.elements.status.textContent, 'Saved output/ring-baseline/snapshot-event-00001.{png,pdf}');
  assert.equal(page.elements.exportItems.hidden, true, 'the menu closes');
});

test('the exported graph gets a background and a caption naming the experiment and moment', async () => {
  const page = await openPage();
  await page.choose('run1');
  await page.scrub(1);
  await page.exportSnapshot();
  const exported = page.clones.at(-1);
  assert.equal(exported.children[0].tagName, 'RECT', 'the background is painted under everything');
  assert.equal(exported.children[1].tagName, 'DEFS');
  const caption = exported.children.at(-1);
  assert.equal(caption.tagName, 'TEXT');
  assert.match(caption.textContent, /^Ring baseline · event 1 of 2 · /);
  assert.equal(exported.attrs.width, '1000');
  assert.ok(!page.elements.graph.children.some(c => c.tagName === 'RECT' || /· event /.test(c.textContent)),
    'the graph on screen gets neither the background nor the caption');
});

test('a refused export reports the observer\'s reason and sends no PDF', async () => {
  const page = await openPage({snapshotStatus: 409});
  await page.choose('run1');
  await page.exportSnapshot();
  assert.equal(page.posts.length, 1);
  assert.match(page.elements.status.textContent, /^Not exported: .*rename one of them first/);
});

test('a graph that cannot be drawn is reported and nothing is sent', async () => {
  const page = await openPage({pngFails: true});
  await page.choose('run1');
  await page.exportSnapshot();
  assert.equal(page.posts.length, 0);
  assert.match(page.elements.status.textContent, /^Not exported: the graph could not be drawn/);
});

test('a refused PDF is reported, keeping the saved PNG', async () => {
  const page = await openPage({pdfStatus: 409});
  await page.choose('run1');
  await page.exportSnapshot();
  assert.equal(page.posts.length, 2);
  assert.match(page.elements.status.textContent,
    /^Saved output\/ring-baseline\/snapshot-event-00001\.png, but not the PDF: .*rename one of them first/);
});

test('the PDF is one page holding the 2000×1000 image, with a valid xref', async () => {
  const page = await openPage();
  await page.choose('run1');
  await page.exportSnapshot();
  const pdf = Buffer.from(await page.posts[1].body.arrayBuffer());
  assert.equal(page.posts[1].body.type, 'application/pdf');
  const text = pdf.toString('latin1');
  assert.ok(text.startsWith('%PDF-1.4\n'));
  assert.ok(text.trimEnd().endsWith('%%EOF'));
  assert.match(text, /\/MediaBox \[0 0 1000 500\]/);
  assert.match(text, /\/Width 2000 \/Height 1000 \/ColorSpace \/DeviceRGB \/BitsPerComponent 8 \/Filter \/FlateDecode/);
  // Every xref entry points at the "N 0 obj" it names.
  const xrefAt = Number(text.match(/startxref\n(\d+)/)[1]);
  const offsets = [...text.slice(xrefAt).matchAll(/^(\d{10}) 00000 n /gm)].map(m => Number(m[1]));
  assert.equal(offsets.length, 5);
  offsets.forEach((at, i) => assert.ok(text.startsWith((i + 1) + ' 0 obj', at), 'object ' + (i + 1)));
  // The image stream inflates to the canvas pixels as RGB, alpha dropped.
  const image = text.match(/\/Length (\d+) >>\nstream\n/g).at(0);
  const start = text.indexOf(image) + image.length, length = Number(image.match(/\d+/)[0]);
  const rgb = require('node:zlib').inflateSync(pdf.subarray(start, start + length));
  assert.equal(rgb.length, 2000 * 1000 * 3);
  assert.ok(rgb.every(b => b === 200));
});

test('Escape and clicks outside close the menu', async () => {
  const page = await openPage();
  await page.choose('run1');
  page.elements.exportMenu.listeners.click({target: page.elements.exportMenu});
  assert.equal(page.elements.exportItems.hidden, false);
  page.documentListeners.keydown({key: 'Escape', target: {tagName: 'BODY'}, preventDefault() {}});
  assert.equal(page.elements.exportItems.hidden, true);
  page.elements.exportMenu.listeners.click({target: page.elements.exportMenu});
  page.documentListeners.click({target: page.elements.status});
  assert.equal(page.elements.exportItems.hidden, true);
});
