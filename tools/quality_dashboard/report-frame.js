// WHY: Opaque origins cannot use site storage. Keep preferences in this
// document only so a theme lookup cannot abort report initialization.
// https://html.spec.whatwg.org/multipage/webstorage.html#dom-localstorage
{
  const values = new Map();

  Object.defineProperty(window, "localStorage", {
    value: {
      get length() {
        return values.size;
      },

      key(index) {
        return Array.from(values.keys())[index] ?? null;
      },

      getItem(key) {
        return values.get(String(key)) ?? null;
      },

      setItem(key, value) {
        values.set(String(key), String(value));
      },

      removeItem(key) {
        values.delete(String(key));
      },

      clear() {
        values.clear();
      },
    },
  });
}

// WHY: Relative fragments in srcdoc resolve against the embedding page.
// A history update may change the frame's fragment, never the outer URL.
// https://html.spec.whatwg.org/multipage/nav-history-apis.html#can-have-its-url-rewritten
{
  const replace = history.replaceState.bind(history);

  history.replaceState = (state, title, url) => {
    const target = typeof url === "string" && url.startsWith("#")
      ? new URL(url, location.href).href
      : url;

    return replace(state, title, target);
  };
}
