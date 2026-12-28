const MINUTE_MS = 60_000;
// A longer break means the bot was not running, so it is not drawn as part of the line.
const GAP_MS = 5 * MINUTE_MS;
const MIN_SPAN_MS = 60 * MINUTE_MS;
const PERIOD_MINUTES = [1, 2, 5, 10, 15];
const MAX_PERIODS = 100;

function middle(sorted) {
  const half = sorted.length / 2;
  return (sorted[Math.ceil(half) - 1] + sorted[Math.floor(half)]) / 2;
}

function summarize(readings) {
  const values = readings.map(point => point.value).sort((a, b) => a - b);
  return {
    at: (readings[0].at + readings.at(-1).at) / 2, value: middle(values), low: values[0], high: values.at(-1),
  };
}

export function buildPremiumChart({points, latest, now, windowHours, entry, exit, stop = null, opened = null}) {
  const windowStart = now - windowHours * 3_600_000;
  const readings = [...points, ...(latest ? [latest] : [])]
    .map(point => ({at: new Date(point.time).getTime(), value: Number(point.kimp_pct)}))
    .filter(point => point.at >= windowStart && point.at <= now && Number.isFinite(point.value))
    .sort((a, b) => a.at - b.at);
  if (!readings.length) return null;
  const start = Math.min(readings[0].at, now - MIN_SPAN_MS); const span = now - start;

  const values = [entry, exit, ...readings.map(point => point.value)];
  const low = Math.min(...values); const high = Math.max(...values);
  const padding = Math.max((high - low) * .1, .05);
  const top = high + padding; const bottom = low - padding;
  const x = at => (at - start) / span * 100;
  const y = value => (top - value) / (top - bottom) * 100;

  const periodMinutes = PERIOD_MINUTES.find(minutes => span / (minutes * MINUTE_MS) <= MAX_PERIODS) ?? PERIOD_MINUTES.at(-1);
  const period = point => Math.floor(point.at / (periodMinutes * MINUTE_MS));
  const runs = [];
  readings.forEach((point, index) => {
    const previous = readings[index - 1];
    if (!index || point.at - previous.at > GAP_MS) runs.push([[point]]);
    else if (period(point) !== period(previous)) runs.at(-1).push([point]);
    else runs.at(-1).at(-1).push(point);
  });
  const trends = runs.map(run => run.map(summarize));
  const last = readings.at(-1);
  // The line ends at the live reading, where the marker is.
  trends.at(-1).push({...trends.at(-1).at(-1), at: last.at, value: last.value});
  const segments = trends.map(trend => trend.map(item => [x(item.at), y(item.value)]));
  const ranges = trends.map(trend => [
    ...trend.map(item => [x(item.at), y(item.high)]), ...trend.map(item => [x(item.at), y(item.low)]).reverse(),
  ]);
  const gaps = segments.slice(1).map((segment, index) => [segments[index].at(-1), segment[0]]);
  const openedAt = opened ? new Date(opened.time).getTime() : null;
  return {
    start,
    periodMinutes,
    segments,
    ranges,
    gaps,
    low: Math.min(...readings.map(point => point.value)),
    high: Math.max(...readings.map(point => point.value)),
    last: {x: x(last.at), y: y(last.value), value: last.value},
    entryY: y(entry),
    exitY: y(exit),
    stopY: stop != null && stop > bottom ? y(stop) : null,
    opened: openedAt >= start && openedAt <= now && opened.kimp_pct != null
      && opened.kimp_pct > bottom && opened.kimp_pct < top
      ? {x: x(openedAt), y: y(opened.kimp_pct)} : null,
  };
}

export function spreadLabels(labels, gap) {
  const sorted = labels.map(label => ({...label})).sort((a, b) => a.y - b.y);
  sorted.forEach((label, index) => { if (index) label.y = Math.max(label.y, sorted[index - 1].y + gap); });
  for (let index = sorted.length - 1; index >= 0; index -= 1) {
    const limit = index === sorted.length - 1 ? 100 : sorted[index + 1].y - gap;
    sorted[index].y = Math.min(sorted[index].y, limit);
  }
  return sorted;
}
