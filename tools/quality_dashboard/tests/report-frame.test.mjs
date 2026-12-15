import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../report-frame.js", import.meta.url), "utf8");

function frame() {
  const window = {};

  Object.defineProperty(window, "localStorage", {
    configurable: true,
    get() {
      throw new Error("Opaque origin");
    },
  });

  const history = {
    replaceState(state, title, url) {
      this.url = url;
    },
  };

  runInNewContext(script, { window, history, location: { href: "about:srcdoc" }, URL });

  return { window, history };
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
