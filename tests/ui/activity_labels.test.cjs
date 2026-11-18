// Exercise the production formatter for both saved legacy and artifact events.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../../observer_ui.html'), 'utf8');
const formatter = html.slice(html.indexOf('function eventLabel('), html.indexOf('function showEvents('));
const eventLabel = vm.runInNewContext(formatter + '\neventLabel;');

test('historical source activity remains visible', () => {
  const label = eventLabel({at: 1, kind: 'activity', node_id: 'a',
    data: {event: 'sent', source_preview: "print('legacy')"}});
  assert.ok(label.includes("print('legacy')"));
});

test('artifact metadata and correlation appear in replay labels', () => {
  const label = eventLabel({at: 1, kind: 'activity', node_id: 'a', data: {
    event: 'completion', kind: 'artifact', artifact_kind: 'python-pyc', digest_prefix: 'abcdef012345',
    size: 1024, stage: 'verification', transfer_id: 'transfer-1', request_id: 'request-1', status: 'success'
  }});
  for (const expected of ['python-pyc', 'abcdef012345', '1024 bytes', 'verification', 'transfer-1', 'request-1']) {
    assert.ok(label.includes(expected));
  }
});

test('empty worker output produces status without empty output fields', () => {
  const label = eventLabel({at: 1, kind: 'activity', node_id: 'b',
    data: {event: 'completion', status: 'success'}});
  assert.ok(label.includes('success'));
  assert.ok(!label.includes('stdout:') && !label.includes('stderr:'));
});
