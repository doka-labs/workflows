import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const dashboard = readFileSync(new URL("../assets/dashboard.js", import.meta.url), "utf8");

function release(tag, counts) {
  const metric = (covered, total) => {
    const counter = { covered, total, percent: (100 * covered) / total };

    return { lines: counter, branches: counter };
  };

  const entries = Object.entries(counts);

  return {
    tag,
    evidence: "available",
    ...metric(
      Object.values(counts).reduce((sum, value) => sum + value, 0),
      entries.length * 10
    ),
    assemblies: Object.fromEntries(entries.map(([name, count]) => [name, metric(count, 10)])),
  };
}

async function comparison(first, second, metric = "line") {
  // WHY: Run the shipped history view and both download handlers without a browser dependency.
  // Leave the initial fetch pending so only the selected pair reaches the table below.
  const element = () => ({ append() {}, setAttribute() {}, click() {}, dataset: {} });

  const observer = class {
    observe() {}
  };

  const downloads = {};

  const context = {
    document: { getElementById: element, createElement: element },
    window: { addEventListener() {} },
    ResizeObserver: observer,
    MutationObserver: observer,
    fetch: () => new Promise(() => {}),
    getComputedStyle: () => ({ getPropertyValue: () => "" }),

    Blob,
    URL: {
      createObjectURL(blob) {
        downloads[blob.type.split(";")[0]] = blob;
      },
      revokeObjectURL() {},
    },
  };

  const views = runInNewContext(dashboard + "\nviews", context);
  let rows;

  context.el = (tag, properties, children) => ({ ...element(), ...properties, children });

  context.table = (headers, data, options) => {
    if (options.name.startsWith("comparison-")) {
      rows = data;

      for (const button of context.exportBar(options.name, headers, data).children) {
        button.on.click();
      }
    }
  };

  const releases = [release("v1", first), release("v2", second)];

  await views.history({ releases }, { metric, channel: "all" }, element());

  return {
    rows,
    json: JSON.parse(await downloads["application/json"].text()),
    csv: await downloads["text/csv"].text(),
  };
}

test("adding an assembly keeps both totals but explains the unavailable delta in the view and exports", async () => {
  // Arrange
  const base = { A: 10 };
  const head = { A: 10, B: 1 };

  // Act
  const { rows, json, csv } = await comparison(base, head);

  // Assert
  assert.equal(rows[0].cells[1], "100.00% (10/10)");
  assert.equal(rows[0].cells[2], "55.00% (11/20)");
  assert.equal(rows[0].cells[3], "n/a");
  assert.equal(rows[0].cells[4], "Different assemblies");

  assert.equal(rows[1].cells[3], "0.00 pp");
  assert.equal(rows[2].cells[3], "n/a");

  assert.equal(json[0].Change, null);
  assert.equal(json[0].Reason, "Different assemblies");
  assert.match(csv, /"All policy assemblies","100","55","","Different assemblies"/);
});

test("removing an assembly also suppresses the aggregate branch delta", async () => {
  // Arrange
  const base = { A: 10, B: 1 };
  const head = { A: 9 };

  // Act
  const { json } = await comparison(base, head, "branch");

  // Assert
  assert.equal(json[0].Change, null);
  assert.equal(json[0].Reason, "Different assemblies");
  assert.equal(json[1].Change, -10);
});

test("replacing one assembly changes scope even when the number of assemblies is unchanged", async () => {
  // Arrange
  const base = { A: 8, B: 4 };
  const head = { A: 9, C: 7 };

  // Act
  const { json } = await comparison(base, head);

  // Assert
  assert.equal(json[0].Change, null);
  assert.equal(json[1].Change, 10);
});

test("reordering the same assemblies preserves the numeric change", async () => {
  // Arrange
  const base = { A: 8, B: 4 };
  const head = { B: 6, A: 9 };

  // Act
  const { rows, json } = await comparison(base, head);

  // Assert
  assert.equal(rows[0].cells[3], "+15.00 pp");
  assert.equal(json[0].Change, 15);
});
