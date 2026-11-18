// A small DOM stand-in for running observer_ui.html's script under node:vm.
// Unlike the per-test stand-ins it keeps parent links, bubbles events, answers simple closest() selectors,
// tracks focus and, like a browser, resets a container's scroll when its children are replaced.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../../observer_ui.html'), 'utf8');

const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r)); };

function createDocument() {
  const document = {activeElement: null, listeners: {}};
  const byId = {};
  function matches(node, selector) {
    return selector.split(',').map(s => s.trim()).some(s =>
      s.startsWith('.') ? node.className.split(/\s+/).includes(s.slice(1))
        : s.startsWith('#') ? node.id === s.slice(1)
          : node.tagName === s.toUpperCase());
  }
  function element(tag) {
    const node = {
      tagName: tag.toUpperCase(), id: '', className: '', children: [], parentNode: null, attrs: {},
      value: '', checked: false, disabled: false, hidden: false, type: '', scrollTop: 0, listeners: {},
      _text: '',
      get textContent() { return this.children.length ? this.children.map(c => c.textContent).join('') : this._text; },
      set textContent(value) { this._detachAll(); this._text = String(value); },
      get lastChild() { return this.children[this.children.length - 1] || null; },
      _detachAll() { for (const child of this.children) child.parentNode = null; this.children = []; },
      _adopt(child) { if (child.parentNode) child.remove(); child.parentNode = this; return child; },
      append(...nodes) { for (const n of nodes) this.children.push(this._adopt(n)); },
      prepend(...nodes) { this.children.unshift(...nodes.map(n => this._adopt(n))); },
      replaceChildren(...nodes) {
        if (this.contains(document.activeElement)) document.activeElement = null;  // a detached field loses focus
        this._detachAll(); this.scrollTop = 0; this.append(...nodes);
      },
      remove() {
        if (!this.parentNode) return;
        if (this.contains(document.activeElement)) document.activeElement = null;
        const siblings = this.parentNode.children;
        siblings.splice(siblings.indexOf(this), 1); this.parentNode = null;
      },
      contains(other) { for (let n = other; n; n = n.parentNode) if (n === this) return true; return false; },
      closest(selector) { for (let n = this; n; n = n.parentNode) if (matches(n, selector)) return n; return null; },
      setAttribute(name, value) { this.attrs[name] = String(value); if (name === 'id') this.id = String(value); },
      getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; },
      addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
      focus() { document.activeElement = this; },
      blur() { if (document.activeElement === this) document.activeElement = null; },
      cloneNode() { const copy = element(tag); copy.children = [...this.children]; return copy; },
    };
    return node;
  }
  // Dispatch from `target` up through its ancestors, then the document, like a bubbling browser event.
  function dispatch(target, type, extra = {}) {
    let stopped = false;
    const event = Object.assign({type, target, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, stopPropagation() { stopped = true; }}, extra);
    for (let n = target; n && !stopped; n = n.parentNode) for (const fn of n.listeners[type] || []) fn(event);
    if (!stopped) for (const fn of document.listeners[type] || []) fn(event);
    return event;
  }
  Object.assign(document, {
    getElementById: id => byId[id] || (byId[id] = Object.assign(element('div'), {id})),
    createElement: element, createElementNS: (_, tag) => element(tag),
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
  });
  return {document, byId, dispatch, element};
}

// Run the page script with `fetch` answered by `respond(url, options)`: return a body (null → 404),
// or {httpStatus, body} for any other status.
async function openPage(respond, {confirmAnswer = true} = {}) {
  const {document, byId, dispatch, element} = createDocument();
  const timers = new Map();
  let nextTimer = 1;
  byId.graph = Object.assign(element('svg'), {id: 'graph'});
  byId.graph.append(element('defs'));  // <defs> stays first
  byId.speed = Object.assign(element('select'), {id: 'speed', value: '1'});
  const requests = [];
  const context = {
    structuredClone, confirm: () => confirmAnswer, console,
    setInterval(fn) { timers.set(nextTimer, fn); return nextTimer++; }, clearInterval(id) { timers.delete(id); },
    Option: function (text, value) { this.text = text; this.value = value; },
    document,
    fetch: async (url, options = {}) => {
      requests.push({url, method: options.method || 'GET', headers: options.headers, body: options.body});
      const answer = await respond(url, options);
      const {httpStatus: status, body} = answer && 'httpStatus' in answer ? answer
        : {httpStatus: answer === null ? 404 : 200, body: answer};
      return {ok: status < 400, status, json: async () => body};
    },
  };
  const script = html.slice(html.indexOf('<script>') + 8, html.indexOf('</script>'));
  vm.runInNewContext(script, context);
  await flush();
  const $ = id => document.getElementById(id);
  const rows = () => $('experimentList').children.filter(n => n.className.split(' ').includes('exp-row'));
  const part = (row, cls) => {
    const found = [];
    const walk = n => { if (n.className.split(/\s+/).includes(cls)) found.push(n); n.children.forEach(walk); };
    walk(row);
    return found[0];
  };
  return {
    $, context, requests, rows, part, flush, dispatch,
    row: id => rows().find(r => r.getAttribute('data-id') === id),
    // Fire the poll the page registered with setInterval (the 1 s experiment-list refresh).
    async poll() { await context.refresh(); await flush(); },
    async click(node) { dispatch(node, 'click'); await flush(); },
    async key(node, key) { const event = dispatch(node, 'keydown', {key}); await flush(); return event; },
  };
}

module.exports = {html, flush, openPage};
