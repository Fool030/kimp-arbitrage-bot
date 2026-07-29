function chartExtent(values) {
  const dataMinimum = Math.min(...values); const dataMaximum = Math.max(...values);
  const spread = dataMaximum - dataMinimum || Math.max(Math.abs(dataMaximum), 1);
  const roughStep = spread / 4; const magnitude = 10 ** Math.floor(Math.log10(roughStep));
  const normalized = roughStep / magnitude;
  const multiplier = normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 2.5 ? 2.5 : normalized <= 5 ? 5 : 10;
  const step = multiplier * magnitude;
  let minimum = Math.floor(dataMinimum / step) * step; let maximum = Math.ceil(dataMaximum / step) * step;
  if (minimum === maximum) { minimum -= step; maximum += step; }
  const intervals = Math.max(Math.round((maximum - minimum) / step), 1);
  const ticks = Array.from({length: intervals + 1}, (_, index) => {
    const value = maximum - index * step;
    return Math.abs(value) < step / 1_000_000 ? 0 : value;
  });
  return {minimum, maximum, step, ticks};
}

function localDateKey(value) {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const year = date.getFullYear(); const month = String(date.getMonth() + 1).padStart(2, '0'); const day = String(date.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

function localDateFromKey(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
  if (!match) return null;
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return localDateKey(date) === value ? date : null;
}

function performanceBucket(point, granularity) {
  const date = new Date(point.timestamp);
  if (granularity === 'day') return {key: localDateKey(date), axisLabel: date.toLocaleDateString(undefined, {month: 'short', day: 'numeric'}), axisSublabel: null, periodLabel: date.toLocaleDateString(undefined, {year: 'numeric', month: 'long', day: 'numeric'})};
  const start = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  if (granularity === 'week') {
    start.setDate(start.getDate() - (start.getDay() + 6) % 7);
    return {key: localDateKey(start), axisLabel: 'Week of', axisSublabel: start.toLocaleDateString(undefined, {month: 'short', day: 'numeric'}), periodLabel: `Week of ${start.toLocaleDateString(undefined, {year: 'numeric', month: 'long', day: 'numeric'})}`};
  }
  start.setDate(1);
  return {key: localDateKey(start).slice(0, 7), axisLabel: start.toLocaleDateString(undefined, {month: 'short', year: 'numeric'}), axisSublabel: null, periodLabel: start.toLocaleDateString(undefined, {month: 'long', year: 'numeric'})};
}

function performanceBuckets(startDate, endDate, granularity) {
  let cursor = localDateFromKey(startDate); const last = localDateFromKey(endDate);
  if (!cursor || !last || cursor > last) return [];
  const buckets = [];
  while (cursor <= last) {
    const definition = performanceBucket({timestamp: cursor}, granularity);
    if (!buckets.length || buckets[buckets.length - 1].key !== definition.key) buckets.push({...definition, items: []});
    if (granularity === 'day') cursor.setDate(cursor.getDate() + 1);
    else if (granularity === 'week') {
      cursor = localDateFromKey(definition.key);
      cursor.setDate(cursor.getDate() + 7);
    } else cursor = new Date(cursor.getFullYear(), cursor.getMonth() + 1, 1);
  }
  return buckets;
}

function buildPerformanceChartSeries(points, granularity, startDate, endDate, roeMode = 'deployed_capital') {
  const intervals = points.slice(1).filter(point => {
    const key = localDateKey(point.timestamp);
    return key && (!startDate || key >= startDate) && (!endDate || key <= endDate);
  });
  const firstDate = startDate || (intervals.length ? localDateKey(intervals[0].timestamp) : '');
  const lastDate = endDate || (intervals.length ? localDateKey(intervals[intervals.length - 1].timestamp) : '');
  const buckets = performanceBuckets(firstDate, lastDate, granularity);
  if (!buckets.length) return {series: [], tradeCount: intervals.length, periodCount: 0};
  const bucketByKey = new Map(buckets.map(bucket => [bucket.key, bucket]));
  intervals.forEach(point => {
    const definition = performanceBucket(point, granularity);
    bucketByKey.get(definition.key)?.items.push(point);
  });
  const benchmarkPoints = intervals.length ? intervals : points.slice(1);
  const hasBenchmark = benchmarkPoints.length > 0 && benchmarkPoints.every(point => point.benchmark_period_profit_krw != null && Number.isFinite(Number(point.benchmark_period_profit_krw)) && point.benchmark_period_roe_pct != null && Number.isFinite(Number(point.benchmark_period_roe_pct)));
  let actualProfit = 0; let actualFactor = 1; let actualRoe = 0; let benchmarkProfit = 0; let benchmarkFactor = 1;
  const series = [{timestamp: `${firstDate}T00:00:00`, axis_label: 'Start', period_label: 'Selected range start', cumulative_profit_krw: 0, cumulative_roe_pct: 0, benchmark_cumulative_profit_krw: hasBenchmark ? 0 : null, benchmark_cumulative_roe_pct: hasBenchmark ? 0 : null}];
  buckets.forEach(bucket => {
    bucket.items.forEach(point => {
      actualProfit += Number(point.trade_profit_krw || 0);
      if (roeMode === 'initial_capital_test') actualRoe += Number(point.trade_roe_pct || 0);
      else actualFactor *= 1 + Number(point.trade_roe_pct || 0) / 100;
      if (hasBenchmark) { benchmarkProfit += Number(point.benchmark_period_profit_krw); benchmarkFactor *= 1 + Number(point.benchmark_period_roe_pct) / 100; }
    });
    const timestamp = bucket.items.length ? bucket.items[bucket.items.length - 1].timestamp : `${bucket.key}${granularity === 'month' ? '-01' : ''}T00:00:00`;
    series.push({
      timestamp, axis_label: bucket.axisLabel, axis_sublabel: bucket.axisSublabel,
      period_label: `${bucket.periodLabel} · ${bucket.items.length} trade${bucket.items.length === 1 ? '' : 's'}`,
      cumulative_profit_krw: actualProfit, cumulative_roe_pct: roeMode === 'initial_capital_test' ? actualRoe : (actualFactor - 1) * 100,
      benchmark_cumulative_profit_krw: hasBenchmark ? benchmarkProfit : null,
      benchmark_cumulative_roe_pct: hasBenchmark ? (benchmarkFactor - 1) * 100 : null
    });
  });
  return {series, tradeCount: intervals.length, periodCount: buckets.length};
}

export {
  buildPerformanceChartSeries,
  chartExtent,
  localDateFromKey,
  localDateKey,
  performanceBucket,
  performanceBuckets,
};
