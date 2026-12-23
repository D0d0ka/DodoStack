const test = require('node:test');
const assert = require('node:assert/strict');
const SubtitleTiming = require('../builtin/DodoTV/app/static/js/subtitle-timing.js');

// Model browsers that reject an invalid interval at either setter.
function cue(start, end) {
  return {
    get startTime() { return start; },
    set startTime(value) { assert.ok(value >= 0 && value <= end); start = value; },
    get endTime() { return end; },
    set endTime(value) { assert.ok(value >= start); end = value; },
  };
}
const times = (item) => [item.startTime, item.endTime];

test('delay, repeated application and reset preserve original timing', () => {
  const timing = new SubtitleTiming();
  const item = cue(1, 2);
  timing.apply([item], 3.5);
  assert.deepEqual(times(item), [4.5, 5.5]);
  timing.apply([item], 3.5);
  assert.deepEqual(times(item), [4.5, 5.5]);
  timing.apply([item], 4);
  assert.deepEqual(times(item), [5, 6]);
  timing.apply([item], 0);
  assert.deepEqual(times(item), [1, 2]);
});

test('earlier captions clamp at zero and fully expired cues recover on reset', () => {
  const timing = new SubtitleTiming();
  const item = cue(1, 2);
  timing.apply([item], -1.5);
  assert.deepEqual(times(item), [0, .5]);
  timing.apply([item], -10);
  assert.deepEqual(times(item), [0, 0]);
  timing.apply([item], 0);
  assert.deepEqual(times(item), [1, 2]);
});

test('a live cue list can reorder without skipping any cues', () => {
  const timing = new SubtitleTiming();
  const items = [cue(0, 1), cue(2, 3), cue(4, 5)];
  const live = { *[Symbol.iterator]() {
    for (let index = 0; index < items.length; index++) yield [...items].sort((a,b) => a.startTime - b.startTime)[index];
  }};
  timing.apply(live, 10);
  assert.deepEqual(items.map(times), [[10,11],[12,13],[14,15]]);
  timing.apply(live, -2);
  assert.deepEqual(items.map(times), [[0,0],[0,1],[2,3]]);
});

test('late-loaded language tracks use the current correction once', () => {
  const timing = new SubtitleTiming();
  const first = cue(1, 4), later = cue(2, 5);
  timing.apply(null, 2);
  timing.apply([first], 2);
  timing.apply([later], 2);
  timing.apply([first, later], 2);
  assert.deepEqual([times(first), times(later)], [[3,6],[4,7]]);
});

test('unbounded and invalid offsets cannot alter cues', () => {
  const timing = new SubtitleTiming();
  const item = cue(1, 3);
  for (const value of [NaN, Infinity, -Infinity, 3600.1, -3600.1, '2']) {
    assert.throws(() => timing.apply([item], value), RangeError);
    assert.deepEqual(times(item), [1,3]);
  }
});
