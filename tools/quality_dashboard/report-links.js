// WHY: The report's sandbox has no popup permission, and the sandbox has no
// setting for selected hosts. The report can only ask this page to open a
// link. This page checks the initial destination. A listed site can redirect.
// "hosts" is defined by report_pages.py from quality-dashboard.json.
// https://html.spec.whatwg.org/multipage/iframe-embed-object.html#attr-iframe-sandbox
window.addEventListener("message", (event) => {
  // WHY: An opaque origin arrives as "null", which any sandboxed document
  // shares. Only the window identifies the report frame.
  // https://html.spec.whatwg.org/multipage/web-messaging.html#authors
  if (event.source !== document.querySelector("iframe").contentWindow) {
    return;
  }

  // WHY: A click in the frame also activates this page. The flag belongs
  // to the window, not a particular link. Require it even where the reader
  // allows popups so a report cannot open tabs on load.
  // https://html.spec.whatwg.org/multipage/interaction.html#activation-notification
  if (typeof event.data?.externalLink !== "string" || !navigator.userActivation?.isActive) {
    return;
  }

  let url;
  try {
    url = new URL(event.data.externalLink);
  } catch {
    return;
  }

  // WHY: "host" includes a port other than 443, so it cannot match an entry.
  // Credentials in front of the host can disguise the destination.
  // https://url.spec.whatwg.org/#dom-url-host
  if (url.protocol !== "https:" || !hosts.includes(url.host) || url.username || url.password) {
    return;
  }

  window.open(url.href, "_blank", "noopener,noreferrer");
});
