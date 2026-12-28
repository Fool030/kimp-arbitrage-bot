import assert from 'node:assert/strict';
import test from 'node:test';

import {
  createDashboardApi,
  requestJson,
} from '../src/kimp_bot/static/api.mjs';

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() {
      return body;
    },
  };
}

test('dashboard API sends state and report reads with JSON headers', async () => {
  const calls = [];
  const api = createDashboardApi(async (path, options) => {
    calls.push({path, options});
    return jsonResponse({path});
  });

  assert.deepEqual(await api.getState(), {path: '/api/state'});
  await api.getPremiumHistory();
  await api.getTradeLogs(25);
  await api.getPerformance(75);

  assert.deepEqual(calls, [
    {
      path: '/api/state',
      options: {headers: {'Content-Type': 'application/json'}},
    },
    {
      path: '/api/premium/history',
      options: {headers: {'Content-Type': 'application/json'}},
    },
    {
      path: '/api/trades/logs?limit=25',
      options: {headers: {'Content-Type': 'application/json'}},
    },
    {
      path: '/api/performance?limit=75',
      options: {headers: {'Content-Type': 'application/json'}},
    },
  ]);
});

test('dashboard API maps mutations to their existing methods and payloads', async () => {
  const calls = [];
  const api = createDashboardApi(async (path, options) => {
    calls.push({path, options});
    return jsonResponse({ok: true});
  });

  await api.refresh();
  await api.updateSettings({symbol: 'BTC'});
  await api.armSession('ARM 10000 KRW');
  await api.armMaximum('ARM MAX');
  await api.disarmSession();
  await api.setAutomation(true);
  await api.openTrade();
  await api.closeTrade();

  assert.deepEqual(
    calls.map(({path, options}) => ({
      path,
      method: options.method,
      body: options.body,
    })),
    [
      {path: '/api/refresh', method: 'POST', body: undefined},
      {
        path: '/api/settings',
        method: 'PATCH',
        body: JSON.stringify({symbol: 'BTC'}),
      },
      {
        path: '/api/control/arm',
        method: 'POST',
        body: JSON.stringify({phrase: 'ARM 10000 KRW'}),
      },
      {
        path: '/api/control/arm-max',
        method: 'POST',
        body: JSON.stringify({phrase: 'ARM MAX'}),
      },
      {path: '/api/control/disarm', method: 'POST', body: undefined},
      {
        path: '/api/control/automation',
        method: 'POST',
        body: JSON.stringify({enabled: true}),
      },
      {path: '/api/trades/open', method: 'POST', body: undefined},
      {path: '/api/trades/close', method: 'POST', body: undefined},
    ],
  );
  assert.ok(calls.every(
    ({options}) => options.headers['Content-Type'] === 'application/json',
  ));
});

test('requestJson exposes API detail and falls back for non-JSON errors', async () => {
  await assert.rejects(
    requestJson(
      async () => jsonResponse({detail: 'Session is not armed'}, 409),
      '/api/trades/open',
    ),
    /Session is not armed/,
  );

  await assert.rejects(
    requestJson(
      async () => ({
        ok: false,
        status: 502,
        async json() {
          throw new SyntaxError('not JSON');
        },
      }),
      '/api/state',
    ),
    /Request failed \(502\)/,
  );
});
