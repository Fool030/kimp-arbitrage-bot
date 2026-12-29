export async function requestJson(fetchImpl, path, options = {}) {
  const response = await fetchImpl(path, {
    headers: {'Content-Type': 'application/json'},
    ...options,
  });
  let body = {};
  try {
    body = await response.json();
  } catch (_) {}
  if (!response.ok) {
    throw new Error(body.detail || `Request failed (${response.status})`);
  }
  return body;
}

export function createDashboardApi(fetchImpl = globalThis.fetch) {
  const request = (path, options) => requestJson(fetchImpl, path, options);

  return {
    getState: () => request('/api/state'),
    getPremiumHistory: () => request('/api/premium/history'),
    getTradeLogs: (limit = 100) => request(`/api/trades/logs?limit=${limit}`),
    getPerformance: (limit = 500) => request(`/api/performance?limit=${limit}`),
    refresh: () => request('/api/refresh', {method: 'POST'}),
    updateSettings: changes => request('/api/settings', {
      method: 'PATCH',
      body: JSON.stringify(changes),
    }),
    armSession: phrase => request('/api/control/arm', {
      method: 'POST',
      body: JSON.stringify({phrase}),
    }),
    armMaximum: phrase => request('/api/control/arm-max', {
      method: 'POST',
      body: JSON.stringify({phrase}),
    }),
    disarmSession: () => request('/api/control/disarm', {method: 'POST'}),
    setAutomation: enabled => request('/api/control/automation', {
      method: 'POST',
      body: JSON.stringify({enabled}),
    }),
    openTrade: () => request('/api/trades/open', {method: 'POST'}),
    closeTrade: () => request('/api/trades/close', {method: 'POST'}),
  };
}
