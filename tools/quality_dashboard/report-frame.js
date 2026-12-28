// WHY: Opaque origins cannot use site storage. Keep preferences in this
// document only so a theme lookup cannot abort report initialization.
// https://html.spec.whatwg.org/multipage/webstorage.html#dom-localstorage
// https://html.spec.whatwg.org/multipage/webstorage.html#dom-sessionstorage
for (const name of ["localStorage", "sessionStorage"]) {
  const values = new Map();

  Object.defineProperty(window, name, {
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

// WHY: A native fragment link uses the embedding page's base URL in srcdoc.
// Handle the click at window so the report's document handlers can cancel
// it first. Resolve the raw fragment against the frame. Setting href also
// repeats a jump after scrolling away from an already selected fragment.
// https://html.spec.whatwg.org/multipage/urls-and-fetching.html#fallback-base-url
// https://html.spec.whatwg.org/multipage/nav-history-apis.html#dom-location-hash
// https://dom.spec.whatwg.org/#dom-event-defaultprevented
window.addEventListener("click", (event) => {
  if (event.defaultPrevented) {
    return;
  }

  const link = event.target.closest?.('a[href^="#"]');
  if (!link) {
    return;
  }

  event.preventDefault();
  location.href = new URL(link.getAttribute("href"), location.href).href;
});

// WHY: The sandbox blocks new tabs, and the page policy blocks other sites
// inside the frame. Without this, a click can replace the report with an
// error page. Ask the embedding page to open the link; report-links.js decides.
// Middle clicks arrive as "auxclick".
// https://html.spec.whatwg.org/multipage/iframe-embed-object.html#attr-iframe-sandbox
// https://www.w3.org/TR/CSP3/#directive-frame-src
// https://www.w3.org/TR/uievents/#event-type-auxclick
function requestExternalLink(event) {
  if (event.defaultPrevented) {
    return;
  }

  const link = event.target.closest?.("a[href]");
  if (!link) {
    return;
  }

  // WHY: A //host link inherits the scheme of the embedding page and can
  // navigate away just like an absolute link. Do not resolve ordinary paths
  // against the wrapper: those belong to the report's own navigation.
  // https://url.spec.whatwg.org/#scheme-relative-special-url-string
  // https://html.spec.whatwg.org/multipage/urls-and-fetching.html#fallback-base-url
  const href = link.getAttribute("href");
  const base = href.trimStart().startsWith("//") ? document.baseURI : undefined;

  let url;
  try {
    url = new URL(href, base);
  } catch {
    return;
  }

  if (url.protocol !== "https:" && url.protocol !== "http:") {
    return;
  }

  event.preventDefault();

  // WHY: An opaque origin cannot read the address of its parent, so it cannot
  // name a target origin. The message holds only a link of a public report.
  // https://html.spec.whatwg.org/multipage/web-messaging.html#dom-window-postmessage
  window.parent.postMessage({ externalLink: url.href }, "*");
}

window.addEventListener("click", requestExternalLink);
window.addEventListener("auxclick", (event) => {
  if (event.button === 1) {
    requestExternalLink(event);
  }
});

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
