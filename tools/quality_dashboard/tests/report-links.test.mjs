import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../report-links.js", import.meta.url), "utf8");
const hosts = ["github.com", "www.rfc-editor.org"];

function page({ isActive = true } = {}) {
  const contentWindow = {};
  const opened = [];
  let receive;

  const window = {
    addEventListener(type, handler) {
      assert.equal(type, "message");
      receive = handler;
    },
    open(...args) {
      opened.push(args);
    },
  };

  const document = { querySelector: () => ({ contentWindow }) };
  const navigator = { userActivation: { isActive } };

  runInNewContext(script, { window, document, navigator, hosts, URL });

  const send = (externalLink, source = contentWindow) => receive({ source, data: { externalLink } });

  return { opened, send, receive, contentWindow };
}

test("a listed host opens in a new tab without access to the report page", () => {
  // Arrange
  const { opened, send } = page();

  // Act
  send("https://www.rfc-editor.org/rfc/rfc7643.txt#section-2");

  // Assert
  assert.deepEqual(opened, [["https://www.rfc-editor.org/rfc/rfc7643.txt#section-2", "_blank", "noopener,noreferrer"]]);
});

test("an address outside the list never opens", () => {
  const addresses = [
    "https://example.com/",
    "https://gist.github.com/",
    "https://github.com.example.com/",
    "https://github.com@example.com/",
    "https://user@github.com/",
    "https://user:secret@github.com/",
    "https://:secret@github.com/",
    "https://github.com:8443/",
    "https://github.com./",
    "http://github.com/",
    "javascript:alert(1)//github.com",
    "data:text/html,github.com",
    "/github.com",
    "//github.com/",
    "",
    undefined,
    { href: "https://github.com/" },
  ];

  for (const address of addresses) {
    // Arrange
    const { opened, send } = page();

    // Act
    send(address);

    // Assert
    assert.deepEqual(opened, [], String(address));
  }
});

test("messages without a link are ignored", () => {
  for (const data of [null, undefined, "https://github.com/", 1]) {
    // Arrange
    const { opened, receive, contentWindow } = page();

    // Act
    receive({ source: contentWindow, data });

    // Assert
    assert.deepEqual(opened, []);
  }
});

test("another window cannot open a listed host", () => {
  // Arrange
  const { opened, send } = page();

  // Act
  send("https://github.com/", {});

  // Assert
  assert.deepEqual(opened, []);
});

test("a report cannot open a listed host without transient activation", () => {
  // Arrange
  const { opened, send } = page({ isActive: false });

  // Act
  send("https://github.com/");

  // Assert
  assert.deepEqual(opened, []);
});
