/* A one-use invitation stays in this tab across sign-in, never localStorage. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.twiggyGroupInvitation = factory();
})(typeof globalThis === 'object' ? globalThis : this, function () {
  const key = 'twiggy-pending-group-invitation';
  const pattern = /^[A-Za-z0-9_-]{20,80}$/;
  function removeFragment(location, history) {
    try { history.replaceState(null, '', location.pathname + location.search); } catch (_) { /* Fragment remains usable. */ }
  }
  function capture(location, history, storage) {
    const match = typeof location.hash === 'string' && location.hash.match(/^#group-invite=([A-Za-z0-9_-]{20,80})$/);
    if (match) {
      try { if (storage) { storage.setItem(key, match[1]); removeFragment(location, history); } } catch (_) { /* Keep the fragment across login. */ }
      return match[1];
    }
    // An explicitly supplied but malformed invitation must not silently
    // revive a different invitation left in this tab from an earlier session.
    if (typeof location.hash === 'string' && location.hash.startsWith('#group-invite=')) {
      try { storage?.removeItem(key); } catch (_) { /* Keep the invalid fragment if storage cannot be cleared. */ return null; }
      removeFragment(location, history);
      return null;
    }
    try { const token = storage?.getItem(key); return pattern.test(token || '') ? token : null; }
    catch (_) { return null; }
  }
  function clear(location, history, storage) {
    try { storage?.removeItem(key); } catch (_) { /* No authority is granted by local state. */ }
    if (typeof location.hash === 'string' && /^#group-invite=[A-Za-z0-9_-]{20,80}$/.test(location.hash)) removeFragment(location, history);
  }
  return {capture, clear};
});
