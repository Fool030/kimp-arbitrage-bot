import assert from 'node:assert/strict';
import test from 'node:test';

import {buildPremiumChart, spreadLabels} from '../src/kimp_bot/static/premium-model.mjs';

const NOW = Date.parse('2026-12-27T12:00:00Z');
const minutesAgo = (minutes, value) => ({
  time: new Date(NOW - minutes * 60_000).toISOString(), kimp_pct: value,
});
const chart = options => buildPremiumChart({
  points: [], latest: null, now: NOW, windowHours: 24, entry: 0, exit: 1.5, ...options,
});

test('chart spans the window and keeps both thresholds in view', () => {
  const result = chart({points: [minutesAgo(1440, 0.4), minutesAgo(720, 0.5)], latest: minutesAgo(0, 0.6)});

  assert.equal(result.segments[0][0][0], 0);
  assert.equal(result.last.x, 100);
  assert.equal(result.last.value, 0.6);
  assert.ok(result.exitY > 0 && result.exitY < result.last.y);
  assert.ok(result.entryY > result.last.y && result.entryY < 100);
});

test('axis starts at the first reading, but never spans less than an hour', () => {
  const twoHours = chart({points: [minutesAgo(120, 0.4), minutesAgo(60, 0.5)], latest: minutesAgo(0, 0.6)});
  assert.equal(twoHours.start, NOW - 120 * 60_000);
  assert.equal(twoHours.segments[0][0][0], 0);
  assert.equal(twoHours.segments[1][0][0], 50);

  const tenMinutes = chart({points: [minutesAgo(10, 0.4)], latest: minutesAgo(0, 0.6)});
  assert.equal(tenMinutes.start, NOW - 60 * 60_000);
});

test('breaks longer than 5 minutes are kept apart from the line', () => {
  const result = chart({
    points: [minutesAgo(200, 0.1), minutesAgo(196, 0.2), minutesAgo(60, 0.3), minutesAgo(56, 0.4)],
  });

  assert.equal(result.segments.length, 2);
  assert.deepEqual(result.gaps, [[result.segments[0].at(-1), result.segments[1][0]]]);
  assert.deepEqual(chart({points: [minutesAgo(5, 0.1), minutesAgo(1, 0.2)]}).gaps, []);
});

test('line follows the middle value of each period and the band keeps its high and low', () => {
  const values = [0.5, 0.9, 0.4, 0.6, 0.5];
  const points = Array.from({length: 900}, (_, index) => minutesAgo(900 - index, values[index % 5]));
  const result = chart({points, latest: minutesAgo(0, 0.7)});
  const [line] = result.segments; const [band] = result.ranges;
  const step = (result.entryY - result.exitY) / 1.5;
  const valueAt = ([, y]) => Number(((result.entryY - y) / step).toFixed(6));

  assert.equal(result.periodMinutes, 10);
  assert.equal(line.length, 92);
  assert.ok(line.slice(0, -2).every(point => valueAt(point) === 0.5));
  assert.equal(valueAt(band[0]), 0.9);
  assert.equal(valueAt(band.at(-1)), 0.4);
  assert.deepEqual(line.at(-1), [result.last.x, result.last.y]);
  assert.equal(result.last.value, 0.7);
  assert.equal(result.high, 0.9);
});

test('short histories are drawn minute by minute and a full day in 15-minute periods', () => {
  assert.equal(chart({points: [minutesAgo(30, 0.4)]}).periodMinutes, 1);
  assert.equal(chart({points: [minutesAgo(120, 0.4)]}).periodMinutes, 2);
  assert.equal(chart({points: [minutesAgo(1440, 0.4)]}).periodMinutes, 15);
});

test('readings outside the window are dropped, and no readings means no chart', () => {
  assert.equal(chart({points: [minutesAgo(1500, 0.1)]}), null);
  assert.equal(chart({}), null);
});

test('stop line and opening marker only appear when they fit the chart', () => {
  const points = [minutesAgo(10, 0.5)];
  const opened = {time: minutesAgo(30).time, kimp_pct: 0.2};

  assert.equal(chart({points, stop: -5}).stopY, null);
  assert.ok(chart({points: [minutesAgo(10, -1.4)], stop: -1.5}).stopY < 100);
  assert.equal(chart({points, opened}).opened.x, 50);
  assert.equal(chart({points, opened: {...opened, time: minutesAgo(2000).time}}).opened, null);
  assert.equal(chart({points, opened: {...opened, kimp_pct: null}}).opened, null);
});

test('edge labels never overlap or leave the chart', () => {
  const labels = spreadLabels([{y: 98}, {y: 97}, {y: 96}, {y: 10}], 7);

  assert.deepEqual(labels.map(label => label.y), [10, 86, 93, 100]);
});
