import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../report-frame.js", import.meta.url), "utf8");

function frame() {
  const listeners = {};
  const window = {
    addEventListener(type, handler) {
      listeners[type] = handler;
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

  runInNewContext(script, { window, history, location, URL });

  return { window, history, location, click: listeners.click };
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
