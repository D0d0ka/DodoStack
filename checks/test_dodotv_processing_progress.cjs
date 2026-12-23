const test = require('node:test');
const assert = require('node:assert/strict');
const { describe } = require('../builtin/DodoTV/app/static/js/processing-progress.js');

test('processing progress is separate from completed transfer and contains real timing', () => {
  const view = describe({ stage: 'converting', percent: 42, processed_seconds: 84,
    duration_seconds: 200, speed: 2, eta_seconds: 58, elapsed_seconds: 42 });
  assert.equal(view.label, 'Converting video');
  assert.equal(view.percent, 42);
  assert.match(view.detail, /1:24 \/ 3:20 processed/);
  assert.match(view.detail, /2\.0× speed/);
  assert.match(view.detail, /0:58 remaining/);
});

test('verification and queued phases are indeterminate; only saved work reaches 100', () => {
  for (const stage of ['preparing', 'probing', 'verifying', 'saving']) {
    assert.equal(describe({ stage }).percent, null);
  }
  assert.equal(describe({ stage: 'converting', percent: 100 }).percent, 99);
  assert.equal(describe({ stage: 'complete' }).percent, 100);
  assert.equal(describe({ stage: 'failed' }).percent, null);
});

test('untrusted and non-finite fields never become labels or percentages', () => {
  const view = describe({ stage: '<script>private error</script>', percent: NaN,
    speed: Infinity, elapsed_seconds: -1 });
  assert.equal(view.label, 'Preparing media');
  assert.equal(view.percent, null);
  assert.doesNotMatch(view.detail, /Infinity|NaN|private/);
});
