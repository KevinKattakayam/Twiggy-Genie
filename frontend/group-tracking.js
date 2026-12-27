(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else root.watchTwiggyGroupTracking = factory;
})(typeof globalThis === 'object' ? globalThis : this, function watchGroupTracking({
  events, read, isActive, onPush, onSnapshot, onFallback, onUnavailable,
  schedule = setTimeout, cancel = clearTimeout
}) {
  let stopped = false, streaming = false, polling = false;
  let timer = null, pending = null;

  function clearPoll() {
    if (timer !== null) cancel(timer);
    timer = null;
  }

  function stop() {
    if (stopped) return;
    stopped = true;
    clearPoll();
    pending?.abort();
    events?.close();
  }

  function active() {
    if (!stopped && !isActive()) stop();
    return !stopped;
  }

  async function refresh(reportUnavailable) {
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    try {
      const snapshot = await read(controller.signal);
      if (active() && pending === controller) onSnapshot(snapshot);
    } catch (_) {
      if (reportUnavailable && active() && pending === controller) onUnavailable();
    } finally {
      if (pending === controller) pending = null;
    }
  }

  async function poll() {
    timer = null;
    if (!active() || streaming) return;
    polling = true;
    await refresh(true);
    polling = false;
    if (active() && !streaming) timer = schedule(poll, 10000);
  }

  function useFallback() {
    streaming = false;
    if (!active() || timer !== null || polling) return;
    onFallback();
    void poll();
  }

  if (events) {
    events.addEventListener('status', event => {
      if (!active()) return;
      let value;
      try { value = JSON.parse(event.data); }
      catch (_) { useFallback(); return; }
      if (typeof value?.state !== 'string') { useFallback(); return; }
      streaming = true;
      clearPoll();
      onPush(value.state);
      if (value.state === 'DELIVERED' || value.state === 'CANCELLED') events.close();
      void refresh(false);
    });
    events.onerror = useFallback;
  } else {
    void poll();
  }
  return stop;
});
