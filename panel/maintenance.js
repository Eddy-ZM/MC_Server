'use strict';
(() => {
  const interval = 3000, timeout = 10000;
  let timer = null, flight = null, generation = 0;
  let active = false, suspended = false, navigating = false;

  function wanted() {
    const data = document.body && document.body.dataset;
    return !suspended && !navigating && Boolean(data &&
      (data.maintenancePage === 'true' || data.maintenanceEntry === 'true'));
  }

  function clearTimer() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  }

  function stop() {
    active = false; generation++; clearTimer();
    const pending = flight; flight = null;
    if (pending) {
      clearTimeout(pending.deadline);
      pending.controller.abort();
    }
  }

  async function check() {
    if (!active || !wanted() || flight) return;
    clearTimer();
    const version = generation;
    const pending = {controller: new AbortController(), deadline: null};
    flight = pending;
    try {
      const response = await Promise.race([
        (async () => {
          const result = await fetch('/api/maintenance', {
            method: 'GET', credentials: 'same-origin', cache: 'no-store',
            signal: pending.controller.signal
          });
          if (!result.ok) return null;
          return result.json();
        })(),
        new Promise((_, reject) => {
          pending.deadline = setTimeout(() => {
            pending.controller.abort();
            reject(new Error('Maintenance check timed out'));
          }, timeout);
        })
      ]);
      if (flight === pending && version === generation && active && wanted() &&
          response && response.enabled === false) {
        navigating = true;
        window.location.replace('/');
      }
    } catch (_) {
      // Keep the announcement during network failures and retry later.
    } finally {
      clearTimeout(pending.deadline);
      if (flight === pending) {
        flight = null;
        if (version === generation && active && wanted()) timer = setTimeout(check, interval);
      }
    }
  }

  function sync() {
    if (!wanted()) { stop(); return; }
    active = true;
    if (!flight && timer === null) void check();
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && active && wanted()) { clearTimer(); void check(); }
  });
  window.addEventListener('pagehide', () => { suspended = true; stop(); });
  window.addEventListener('pageshow', () => { suspended = false; sync(); });
  window.MaintenanceRecovery = {sync};
  sync();
})();
