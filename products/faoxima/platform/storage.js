// Faoxima and the Telegram SDK use shared keys and clear() during reload.
// Scope those calls to the current installation on this hostname.
(() => {
  const prefix = location.pathname.split('/')[1] + ':';
  for (const name of ['sessionStorage', 'localStorage']) {
    try {
      const storage = window[name];
      const keys = () => Object.keys(storage).filter(k => k.startsWith(prefix));
      Object.defineProperty(window, name, { configurable: true, value: {
        getItem: key => storage.getItem(prefix + key),
        setItem: (key, value) => storage.setItem(prefix + key, value),
        removeItem: key => storage.removeItem(prefix + key),
        clear: () => keys().forEach(k => storage.removeItem(k)),
        key: i => keys()[i]?.slice(prefix.length) ?? null,
        get length() { return keys().length; }
      }});
    } catch { /* WebViews can disable storage. */ }
  }
})();
