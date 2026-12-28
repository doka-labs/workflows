import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../report-frame.js", import.meta.url), "utf8");

function frame() {
  const listeners = {};
  const messages = [];
  const window = {
    addEventListener(type, handler) {
      (listeners[type] ??= []).push(handler);
    },
    parent: {
      postMessage(data) {
        messages.push(data.externalLink);
      },
    },
  };

  for (const name of ["localStorage", "sessionStorage"]) {
    Object.defineProperty(window, name, {
      configurable: true,
      get() {
        throw new Error("Opaque origin");
      },
    });
  }

  const history = {
    replaceState(state, title, url) {
      this.url = url;
    },
  };

  const location = { href: "about:srcdoc" };

  const document = { baseURI: "https://example.org/project/quality/reports/first/" };

  runInNewContext(script, { window, history, location, document, URL });

  const dispatch = (type, event) => listeners[type].forEach((handler) => handler(event));

  return { window, history, location, messages, dispatch, click: (event) => dispatch("click", event) };
}

function linkEvent(href, options = {}) {
  const link = { getAttribute: () => href };

  return {
    button: 0,
    defaultPrevented: false,
    target: {
      closest: (selector) => selector === "a[href]" || href.startsWith("#") ? link : null,
    },
    preventDefault() {
      this.defaultPrevented = true;
    },
    ...options,
  };
}

test("theme preferences survive filtering but never reach another report", () => {
  // Arrange
  const first = frame();
  const second = frame();

  // Act
  first.window.localStorage.setItem("theme", "dark");

  // Assert
  assert.equal(first.window.localStorage.getItem("theme"), "dark");
  assert.equal(second.window.localStorage.getItem("theme"), null);
});

test("a relative selection fragment stays on the srcdoc URL", () => {
  // Arrange
  const { history } = frame();

  // Act
  history.replaceState(null, "", "#RFC7642-4-L944");

  // Assert
  assert.equal(history.url, "about:srcdoc#RFC7642-4-L944");
});

test("session preferences are separate from local preferences and other frames", () => {
  // Arrange
  const first = frame();
  const second = frame();

  // Act
  first.window.localStorage.setItem("theme", "dark");
  first.window.sessionStorage.setItem("theme", "light");

  // Assert
  assert.equal(first.window.localStorage.getItem("theme"), "dark");
  assert.equal(first.window.sessionStorage.getItem("theme"), "light");
  assert.equal(second.window.sessionStorage.getItem("theme"), null);
});

test("clicking a child of a fragment link navigates within the current report", () => {
  // Arrange
  const { click, location } = frame();
  const link = { getAttribute: () => "#section" };
  const event = {
    target: { closest: (selector) => selector === 'a[href^="#"]' ? link : null },
    preventDefault() {
      this.defaultPrevented = true;
    },
  };

  // Act
  click(event);

  // Assert
  assert.equal(event.defaultPrevented, true);
  assert.equal(location.href, "about:srcdoc#section");
});

test("a report can cancel its own fragment navigation", () => {
  // Arrange
  const { click, location } = frame();
  const event = { defaultPrevented: true, target: { closest: () => ({ getAttribute: () => "#skip" }) } };

  // Act
  click(event);

  // Assert
  assert.equal(location.href, "about:srcdoc");
});

test("left and middle clicks hand an external link to the embedding page", () => {
  for (const [type, button] of [["click", 0], ["auxclick", 1]]) {
    // Arrange
    const { dispatch, messages } = frame();
    const event = linkEvent("https://github.com/scim2/test-suite", { button });

    // Act
    dispatch(type, event);

    // Assert
    assert.deepEqual(messages, ["https://github.com/scim2/test-suite"]);
    assert.equal(event.defaultPrevented, true);
  }
});

test("a scheme-relative link cannot replace the report before the page checks its host", () => {
  // Arrange
  const { click, messages } = frame();
  const event = linkEvent("//other.example/path?q=1#title");

  // Act
  click(event);

  // Assert
  assert.equal(event.defaultPrevented, true);
  assert.deepEqual(messages, ["https://other.example/path?q=1#title"]);
});

test("other links, other buttons and canceled clicks keep their behavior", () => {
  const cases = [
    ["click", linkEvent("#section")],
    ["click", linkEvent("details.html")],
    ["click", linkEvent("/details.html")],
    ["click", linkEvent("mailto:team@example.com")],
    ["click", linkEvent("javascript:void 0")],
    ["click", linkEvent("https://github.com/", { defaultPrevented: true })],
    ["click", linkEvent("https://github.com/", { target: { closest: () => null } })],
    ["auxclick", linkEvent("https://github.com/", { button: 2 })],
  ];

  for (const [type, event] of cases) {
    // Arrange
    const { dispatch, messages } = frame();

    // Act
    dispatch(type, event);

    // Assert
    assert.deepEqual(messages, []);
  }
});
