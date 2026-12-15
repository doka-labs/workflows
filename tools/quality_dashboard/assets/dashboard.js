// The quality dashboard: reads the data files beside the page and draws the view the page names.
//
// WHY: Coverage percentages are computed at build time (projection.py). The reader can compare arbitrary pairs,
// but this script never decides whether a release met its policy. All text from data files reaches the page
// through textContent, so a class or file name is never parsed as HTML.

const root = document.getElementById("qd-root");
const view = root.dataset.view;
const charts = new Map();

// WHY: Each view under construction has its own list of charts to create. A selection can change while an earlier
// view still loads its data; with one shared list, the charts of the discarded view were created for elements that
// never reached the page.
const pending = new WeakMap();

const cache = new Map();
let generation = 0;

// WHY: The query string is the state of the page, so a link reproduces a view and Back/Forward walk through it.
const KEYS = ["release", "metric", "channel", "assembly", "class", "file", "base", "head", "q", "uncovered"];

function state() {
  const query = new URLSearchParams(location.search);
  const value = {};

  for (const key of KEYS) {
    value[key] = query.get(key);
  }

  value.metric = value.metric === "branch" ? "branch" : "line";
  value.channel = ["stable", "prerelease"].includes(value.channel) ? value.channel : "all";

  return value;
}

function navigate(changes, replace = false) {
  const query = new URLSearchParams(location.search);

  for (const [key, value] of Object.entries(changes)) {
    if (value === null || value === undefined || value === "") {
      query.delete(key);
    } else {
      query.set(key, String(value));
    }
  }

  const url = `${location.pathname}${query.size ? "?" + query : ""}`;

  // WHY: Typing in a search box would otherwise add one history entry per key.
  history[replace ? "replaceState" : "pushState"](null, "", url);
  render();
}

async function load(path) {
  // WHY: Only files below data/ of this site are read; the path is built from catalog values checked at build time.
  if (!cache.has(path)) {
    cache.set(
      path,
      fetch(`data/${path}`)
        .then((response) => {
          if (!response.ok) {
            throw new Error(`data/${path}: HTTP ${response.status}`);
          }

          return response.json();
        })
        .catch((error) => {
          cache.delete(path);
          throw error;
        })
    );
  }

  return cache.get(path);
}

function el(tag, properties = {}, children = []) {
  const node = document.createElement(tag);

  for (const [key, value] of Object.entries(properties)) {
    if (key === "text") {
      node.textContent = value;
    } else if (key === "on") {
      for (const [event, handler] of Object.entries(value)) {
        node.addEventListener(event, handler);
      }
    } else if (value !== null && value !== undefined && value !== false) {
      node.setAttribute(key, value === true ? "" : value);
    }
  }

  for (const child of [].concat(children)) {
    if (child) {
      node.append(child);
    }
  }

  return node;
}

function percent(metric) {
  return !metric || metric.percent === null ? "n/a" : `${metric.percent.toFixed(2)}%`;
}

function counter(metric) {
  return metric ? `${metric.covered}/${metric.total}` : "n/a";
}

function points(value) {
  // WHY: A difference of two percentages is given in percentage points, with its sign.
  return value === null || value === undefined ? "n/a" : `${value > 0 ? "+" : ""}${value.toFixed(2)} pp`;
}

function pick(item, metric) {
  return item ? (metric === "branch" ? item.branches : item.lines) : null;
}

function table(headers, rows, options = {}) {
  // WHY: Without a sort column the rows keep the order they were given in, which for releases is the order of
  // their versions; sorting tags as text would put 1.10.0 before 1.2.0.
  const sort = { column: options.sort === undefined ? 0 : options.sort, descending: false };
  const body = el("tbody");

  const draw = () => {
    const ordered =
      sort.column === null
        ? rows
        : [...rows].sort((left, right) => {
            const a = left.sort[sort.column];
            const b = right.sort[sort.column];

            // WHY: Rows without a value stay at the end in both directions; they are not the lowest value.
            if (a === null || b === null) {
              return (a === null) - (b === null);
            }

            const order = typeof a === "number" ? a - b : String(a).localeCompare(String(b));

            return sort.descending ? -order : order;
          });

    body.replaceChildren(
      ...ordered.map((row) =>
        el(
          "tr",
          { class: row.class ?? null },
          row.cells.map((cell) => el("td", {}, cell instanceof Node ? cell : document.createTextNode(cell)))
        )
      )
    );
  };

  const head = el(
    "tr",
    {},
    headers.map((header, column) =>
      el(
        "th",
        { scope: "col" },
        el("button", {
          type: "button",
          text: header,
          on: {
            click: () => {
              sort.descending = sort.column === column ? !sort.descending : false;
              sort.column = column;

              draw();
            },
          },
        })
      )
    )
  );

  draw();
  const wrapper = el("div", { class: "qd-table" }, el("table", {}, [el("thead", {}, head), body]));

  if (options.name) {
    wrapper.prepend(exportBar(options.name, headers, rows));
  }

  return wrapper;
}

function exportBar(name, headers, rows) {
  const save = (type, extension, content) => {
    const link = el("a", {
      href: URL.createObjectURL(new Blob([content], { type })),
      download: `${name}.${extension}`,
    });

    link.click();
    URL.revokeObjectURL(link.href);
  };

  const csv = () => {
    const cell = (value) => {
      let text = value === null || value === undefined ? "" : String(value);

      // WHY: A spreadsheet reads a cell that starts with one of these characters as a formula; OWASP's mitigation
      // is to "prepend each cell field with a single quote". Numbers are written as they are, so a negative delta
      // stays a number.
      // https://community.owasp.org/attacks/CSV_Injection
      if (typeof value !== "number" && /^[=+\-@\t\r]/.test(text)) {
        text = `'${text}`;
      }

      return `"${text.replaceAll('"', '""')}"`;
    };

    return [headers, ...rows.map((row) => row.sort)].map((line) => line.map(cell).join(",")).join("\r\n") + "\r\n";
  };

  return el("p", { class: "qd-export" }, [
    el("button", { type: "button", text: "CSV", on: { click: () => save("text/csv;charset=utf-8", "csv", csv()) } }),
    el("button", {
      type: "button",
      text: "JSON",
      on: {
        click: () =>
          save(
            "application/json",
            "json",
            JSON.stringify(
              rows.map((row) => Object.fromEntries(headers.map((header, index) => [header, row.sort[index]]))),
              null,
              2
            )
          ),
      },
    }),
  ]);
}

function select(label, options, current, onChange) {
  const control = el(
    "select",
    { on: { change: (event) => onChange(event.target.value) } },
    options.map(([value, text]) => el("option", { value, text, selected: value === current }))
  );

  return el("label", { class: "qd-control" }, [el("span", { text: label }), control]);
}

function colors() {
  // WHY: DocFX's modern template marks the active theme on the root element; the charts read their text and line
  // colors from the page so both themes stay readable.
  const style = getComputedStyle(root);

  return {
    text: style.getPropertyValue("--qd-text").trim(),
    grid: style.getPropertyValue("--qd-grid").trim(),
    line: style.getPropertyValue("--qd-line").trim(),
    branch: style.getPropertyValue("--qd-branch").trim(),
    low: style.getPropertyValue("--qd-low").trim(),
    high: style.getPropertyValue("--qd-high").trim(),
    none: style.getPropertyValue("--qd-none").trim(),
  };
}

function chart(parent, label, option, onClick) {
  const box = el("div", { class: "qd-chart", role: "img", "aria-label": label });
  parent.append(box);

  if (typeof echarts === "undefined") {
    // WHY: Without the chart library every view still has its table; the chart area says why it is empty.
    box.textContent = "The chart library did not load; the tables on this page hold the same values.";
    return;
  }

  // WHY: ECharts sizes a chart from its element, which has a size only once it is part of the page; the chart is
  // therefore created after the view has been attached (draw).
  let page = parent;

  while (page && !pending.has(page)) {
    page = page.parentNode;
  }

  pending.get(page).push({ box, option, onClick });
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (character) => `&#${character.charCodeAt(0)};`);
}

function tooltipText(point) {
  // WHY: The default text of an axis tooltip: the axis value, then each series with its value.
  const points = [].concat(point);

  return [
    points[0].axisValueLabel ?? points[0].name,
    ...points.map((item) => `${item.seriesName ? item.seriesName + ": " : ""}${item.value ?? "n/a"}`),
  ].join("\n");
}

function draw(page) {
  const palette = colors();

  for (const { box, option, onClick } of pending.get(page)) {
    const marks = option.series.reduce(
      (sum, series) => sum + (series.data ?? []).reduce((count, item) => count + 1 + (item?.children?.length ?? 0), 0),
      0
    );

    // WHY: The SVG renderer "won't be blurry when zooming in"; "for larger amounts of data (>1k is an experience
    // value), canvas renderer is always recommended", so a chart with more marks than that uses canvas.
    // https://echarts.apache.org/handbook/en/best-practices/canvas-vs-svg/
    const instance = echarts.init(box, null, { renderer: marks > 1000 ? "canvas" : "svg" });
    const format = option.tooltip?.formatter ?? tooltipText;

    instance.setOption({
      textStyle: { color: palette.text },
      aria: { enabled: true },
      ...option,

      // WHY: A tooltip is HTML by default ("extra DOM element is used for tooltip"), and class and file names
      // come from the data, so every tooltip text is escaped here before ECharts inserts it.
      // https://github.com/apache/echarts-doc/blob/master/en/option/component/tooltip.md
      tooltip: { ...option.tooltip, formatter: (point) => escapeHtml(format(point)).replaceAll("\n", "<br>") },
    });

    if (onClick) {
      instance.on("click", onClick);
    }

    charts.set(box, instance);
  }
}

function clearCharts() {
  for (const instance of charts.values()) {
    instance.dispose();
  }

  charts.clear();
}

new ResizeObserver(() => {
  for (const instance of charts.values()) {
    instance.resize();
  }
}).observe(root);

// WHY: A theme switch changes the colors the charts read from the page, so they are drawn again.
new MutationObserver(() => render()).observe(document.documentElement, {
  attributes: true,
  attributeFilter: ["data-bs-theme"],
});

window.addEventListener("popstate", () => render());

function visible(catalog, current) {
  return catalog.releases.filter(
    (release) => current.channel === "all" || (current.channel === "prerelease") === release.prerelease
  );
}

function releasePicker(catalog, tag, key = "release", label = "Release") {
  return select(
    label,
    catalog.releases
      .map((release) => [release.tag, `${release.tag}${release.evidence === "available" ? "" : " (no evidence)"}`])
      .reverse(),
    tag,
    (value) => navigate({ [key]: value, assembly: null, class: null, file: null })
  );
}

function metricPicker(current) {
  return select(
    "Metric",
    [
      ["line", "Line coverage"],
      ["branch", "Branch coverage"],
    ],
    current.metric,
    (value) => navigate({ metric: value })
  );
}

function link(text, href) {
  return el("a", { href, text });
}

function commitUrl(catalog, commit) {
  return `https://github.com/${catalog.repository}/commit/${commit}`;
}

async function summaryOf(catalog, tag) {
  const release = catalog.releases.find((item) => item.tag === tag);

  return release && release.evidence === "available" ? load(`releases/${tag}.json`) : null;
}

function missing(tag) {
  return el("p", {
    class: "qd-note",
    text: `${tag} was released without quality evidence, so nothing was measured for it here.`,
  });
}

const views = {
  async overview(catalog, current, page) {
    const tag = current.release ?? catalog.documentationTag;
    const release = catalog.releases.find((item) => item.tag === tag);

    page.append(el("div", { class: "qd-controls" }, releasePicker(catalog, tag)));

    if (!release || release.evidence !== "available") {
      page.append(missing(tag));
      return;
    }

    const summary = await summaryOf(catalog, tag);

    const tile = (label, value, note, href) =>
      el("a", { class: "qd-tile", href }, [
        el("span", { class: "qd-tile-label", text: label }),
        el("span", { class: "qd-tile-value", text: value }),
        el("span", { class: "qd-tile-note", text: note }),
      ]);

    page.append(
      el("div", { class: "qd-tiles" }, [
        tile(
          "Line coverage",
          percent(release.lines),
          `${counter(release.lines)} lines`,
          `coverage.html?release=${tag}`
        ),
        tile(
          "Branch coverage",
          percent(release.branches),
          `${counter(release.branches)} branches`,
          `coverage.html?release=${tag}&metric=branch`
        ),

        // WHY: The sum of all executions reads as a number of tests; the tile counts the runs, and the page behind it
        // shows each run with its own numbers.
        tile(
          "Test runs",
          String(release.tests.runs),
          `${release.tests.projects} test project(s), no failed test`,
          `tests.html?release=${tag}`
        ),

        tile(
          "Quality gates",
          "passed",
          `${summary.gates.length} gate(s) qualified this release`,
          `gates.html?release=${tag}`
        ),
      ])
    );

    const regression = summary.regression;

    page.append(
      el("dl", { class: "qd-facts" }, [
        el("dt", { text: "Commit" }),
        el("dd", {}, link(summary.identity.commit.slice(0, 12), commitUrl(catalog, summary.identity.commit))),

        el("dt", { text: "Release line" }),
        el("dd", { text: summary.identity.releaseLine }),

        el("dt", { text: "Qualified" }),
        el("dd", { text: summary.identity.qualifiedAt }),

        el("dt", { text: "Against previous release" }),
        el("dd", {
          text: regression.baseline
            ? `${regression.baseline}: lines ${points(regression.lines)}, branches ${points(regression.branches)}`
            : regression.reason,
        }),
      ])
    );
  },

  async coverage(catalog, current, page) {
    const tag = current.release ?? catalog.documentationTag;
    page.append(el("div", { class: "qd-controls" }, [releasePicker(catalog, tag), metricPicker(current)]));

    const summary = await summaryOf(catalog, tag);

    if (!summary) {
      page.append(missing(tag));
      return;
    }

    const name = current.metric === "branch" ? "Branch" : "Line";
    const floor = (item) => (current.metric === "branch" ? item.minimumBranchPercent : item.minimumLinePercent);

    page.append(
      el("h2", { text: "Assemblies" }),
      table(
        ["Assembly", "Covered", "Total", `${name} coverage`, "Floor", "Policy"],
        summary.assemblies.map((item) => {
          const metric = pick(item, current.metric);

          return {
            cells: [
              el("a", { href: `?release=${tag}&metric=${current.metric}&assembly=${item.id}`, text: item.name }),
              String(metric.covered),
              String(metric.total),
              percent(metric),
              floor(item) === null ? "no branches allowed" : `${floor(item)}%`,
              item.status,
            ],
            sort: [item.name, metric.covered, metric.total, metric.percent, floor(item), item.status],
          };
        }),
        { name: `assemblies-${tag}` }
      )
    );

    // WHY: Each assembly has its own floors, so the floors are a column of the table; one line across the chart
    // would claim a project-wide threshold that no policy has.
    chart(
      page,
      `${name} coverage per assembly`,
      {
        grid: { left: 8, right: 24, top: 8, bottom: 8, containLabel: true },
        xAxis: { type: "value", max: 100, axisLabel: { formatter: "{value}%" } },
        yAxis: { type: "category", data: summary.assemblies.map((item) => item.name) },

        series: [
          {
            type: "bar",
            itemStyle: { color: colors()[current.metric] },
            data: summary.assemblies.map((item) => pick(item, current.metric).percent ?? "-"),
          },
        ],

        tooltip: {
          formatter: (point) =>
            `${point.name}: ${percent(pick(summary.assemblies[point.dataIndex], current.metric))} (${counter(pick(summary.assemblies[point.dataIndex], current.metric))})`,
        },
      },
      (point) => navigate({ assembly: summary.assemblies[point.dataIndex].id, class: null })
    );

    const weighted = summary.assemblies
      .flatMap((assembly) => assembly.classes.map((item) => ({ assembly, item })))
      .filter(({ item }) => pick(item, current.metric).total > 0);
    const palette = colors();

    page.append(el("h2", { text: "Distribution" }));

    // WHY: The area is the number of lines or branches and the color is their coverage, so a large uncovered
    // class is large and red; an area by percentage would make a tiny class as prominent as a huge one.
    chart(
      page,
      `${name} coverage by size of class`,
      {
        visualMap: {
          min: 0,
          max: 100,
          dimension: 1,
          inRange: { color: [palette.low, palette.high] },
          textStyle: { color: palette.text },
          orient: "horizontal",
          left: "center",
          bottom: 0,
        },

        series: [
          {
            type: "treemap",
            roam: false,
            nodeClick: false,
            breadcrumb: { show: false },
            bottom: 48,
            data: summary.assemblies.map((assembly) => ({
              name: assembly.name,
              children: assembly.classes
                .filter((item) => pick(item, current.metric).total > 0)
                .map((item) => ({
                  name: item.name,
                  value: [pick(item, current.metric).total, pick(item, current.metric).percent],
                  link: { assembly: assembly.id, class: item.id },
                })),
            })),
          },
        ],

        tooltip: {
          formatter: (point) =>
            Array.isArray(point.value)
              ? `${point.name}: ${point.value[1].toFixed(2)}% of ${point.value[0]}`
              : point.name,
        },
      },
      (point) =>
        point.data.link &&
        (location.href = `source.html?release=${tag}&assembly=${point.data.link.assembly}&class=${point.data.link.class}`)
    );

    page.append(el("h2", { text: "Hotspots" }));

    chart(
      page,
      `Classes by size and ${name.toLowerCase()} coverage`,
      {
        grid: { left: 8, right: 24, top: 16, bottom: 8, containLabel: true },
        xAxis: {
          type: "log",
          name: current.metric === "branch" ? "branches" : "lines",
          nameLocation: "middle",
          nameGap: 24,
        },
        yAxis: { type: "value", max: 100, axisLabel: { formatter: "{value}%" } },

        series: [
          {
            type: "scatter",
            symbolSize: 7,
            itemStyle: { color: palette[current.metric], opacity: 0.6 },
            data: weighted.map(({ item }) => [pick(item, current.metric).total, pick(item, current.metric).percent]),
          },
        ],

        tooltip: {
          formatter: (point) => {
            const metric = pick(weighted[point.dataIndex].item, current.metric);

            return `${weighted[point.dataIndex].item.name}: ${percent(metric)}, ${metric.total - metric.covered} uncovered of ${metric.total}`;
          },
        },
      },
      (point) => {
        const { assembly, item } = weighted[point.dataIndex];

        location.href = `source.html?release=${tag}&assembly=${assembly.id}&class=${item.id}`;
      }
    );

    page.append(el("h2", { text: "Critical classes" }));

    page.append(
      summary.criticalClasses.length === 0
        ? el("p", { class: "qd-note", text: "The policy of this release names no critical class." })
        : table(
            ["Class", "Assembly", "Line coverage", "Line floor", "Branch coverage", "Branch floor", "Policy"],
            summary.criticalClasses.map((item) => ({
              cells: [
                item.class,
                item.assembly,
                percent(item.lines),
                `${item.minimumLinePercent}%`,
                percent(item.branches),
                item.minimumBranchPercent === null ? "no branches allowed" : `${item.minimumBranchPercent}%`,
                item.status,
              ],
              sort: [
                item.class,
                item.assembly,
                item.lines.percent,
                item.minimumLinePercent,
                item.branches.percent,
                item.minimumBranchPercent,
                item.status,
              ],
            })),
            { name: `critical-classes-${tag}` }
          )
    );

    const assembly = summary.assemblies.find((item) => String(item.id) === current.assembly);

    if (assembly) {
      const filter = (current.q ?? "").toLowerCase();

      page.append(
        el("h2", { text: `Classes of ${assembly.name}` }),
        el(
          "div",
          { class: "qd-controls" },
          el("label", { class: "qd-control" }, [
            el("span", { text: "Filter by name" }),
            el("input", {
              type: "search",
              value: current.q ?? "",
              on: { change: (event) => navigate({ q: event.target.value }, true) },
            }),
          ])
        ),
        table(
          ["Class", "Covered", "Total", `${name} coverage`, "Critical"],
          assembly.classes
            .filter((item) => item.name.toLowerCase().includes(filter))
            .map((item) => {
              const metric = pick(item, current.metric);

              return {
                cells: [
                  el("a", {
                    href: `source.html?release=${tag}&assembly=${assembly.id}&class=${item.id}`,
                    text: item.name,
                  }),
                  String(metric.covered),
                  String(metric.total),
                  percent(metric),
                  item.critical ? "yes" : "",
                ],
                sort: [item.name, metric.covered, metric.total, metric.percent, item.critical ? "yes" : ""],
              };
            }),
          { name: `classes-${assembly.name}-${tag}`, sort: 3 }
        )
      );
    }
  },

  async history(catalog, current, page) {
    const releases = visible(catalog, current);
    const lines = [...new Set(catalog.releases.map((release) => release.line).filter(Boolean))];

    page.append(
      el("div", { class: "qd-controls" }, [
        select(
          "Channel",
          [
            ["all", "All releases"],
            ["stable", "Stable"],
            ["prerelease", "Pre-releases"],
          ],
          current.channel,
          (value) => navigate({ channel: value })
        ),
        metricPicker(current),
      ])
    );

    const palette = colors();

    const series = (label, key, color) => ({
      name: label,
      type: "line",
      color,

      // WHY: A release without evidence is a gap in the line; connecting its neighbors would draw a value that
      // nobody measured, and 0 would draw a collapse that never happened.
      connectNulls: false,
      data: releases.map((release) => (release[key] ? release[key].percent : null)),
    });

    chart(
      page,
      "Line and branch coverage per release",
      {
        legend: { textStyle: { color: palette.text } },
        grid: { left: 8, right: 24, top: 32, bottom: 56, containLabel: true },
        xAxis: { type: "category", data: releases.map((release) => release.tag) },
        yAxis: { type: "value", max: 100, axisLabel: { formatter: "{value}%" }, scale: true },
        dataZoom: [{ type: "inside" }, { type: "slider" }],

        series: [series("Line coverage", "lines", palette.line), series("Branch coverage", "branches", palette.branch)],
        tooltip: { trigger: "axis" },
      },
      (point) => (location.href = `index.html?release=${releases[point.dataIndex].tag}`)
    );

    const assemblies = [...new Set(releases.flatMap((release) => Object.keys(release.assemblies)))].sort();

    page.append(el("h2", { text: "Assemblies over releases" }));

    chart(
      page,
      "Coverage per assembly and release",
      {
        grid: { left: 8, right: 24, top: 8, bottom: 56, containLabel: true },
        xAxis: { type: "category", data: releases.map((release) => release.tag) },
        yAxis: { type: "category", data: assemblies },

        visualMap: {
          min: 0,
          max: 100,
          calculable: false,
          orient: "horizontal",
          left: "center",
          bottom: 0,
          inRange: { color: [palette.low, palette.high] },
          textStyle: { color: palette.text },
        },

        // WHY: A cell exists only where the assembly was measured in that release; a missing cell keeps the
        // background instead of the color of 0%.
        series: [
          {
            type: "heatmap",
            data: releases.flatMap((release, column) =>
              assemblies.flatMap((assembly, row) => {
                const metric = pick(release.assemblies[assembly], current.metric);

                return metric && metric.percent !== null ? [[column, row, Number(metric.percent.toFixed(2))]] : [];
              })
            ),
          },
        ],

        tooltip: {
          formatter: (point) => `${assemblies[point.value[1]]} in ${releases[point.value[0]].tag}: ${point.value[2]}%`,
        },
      },
      (point) => (location.href = `coverage.html?release=${releases[point.value[0]].tag}&metric=${current.metric}`)
    );

    page.append(
      el("h2", { text: "Releases" }),
      table(
        [
          "Release",
          "Line",
          "Line coverage",
          "Branch coverage",
          "Previous release",
          "Lines against it",
          "Branches against it",
        ],
        releases.map((release) => ({
          cells: [
            el("a", { href: `index.html?release=${release.tag}`, text: release.tag }),
            release.line ?? "unknown",
            percent(release.lines),
            percent(release.branches),
            release.regression?.baseline ?? "n/a",
            points(release.regression?.lines),
            points(release.regression?.branches),
          ],
          sort: [
            release.tag,
            release.line,
            release.lines?.percent ?? null,
            release.branches?.percent ?? null,
            release.regression?.baseline ?? null,
            release.regression?.lines ?? null,
            release.regression?.branches ?? null,
          ],
        })),
        { name: "releases", sort: null }
      )
    );

    const measured = catalog.releases.filter((release) => release.evidence === "available");

    page.append(el("h2", { text: "Compare two releases" }));

    if (measured.length < 2) {
      page.append(el("p", { class: "qd-note", text: "A comparison needs two releases with evidence." }));
    } else {
      const base = measured.find((release) => release.tag === current.base) ?? measured[measured.length - 2];
      const head = measured.find((release) => release.tag === current.head) ?? measured[measured.length - 1];
      const options = measured.map((release) => [release.tag, release.tag]).reverse();

      page.append(
        el("div", { class: "qd-controls" }, [
          select("Base", options, base.tag, (value) => navigate({ base: value })),
          select("Head", options, head.tag, (value) => navigate({ head: value })),
        ])
      );

      // WHY: Adding a poorly covered assembly can lower the total even when every shared assembly improves.
      // Match tools/quality_dashboard/comparison.py (compare) for arbitrary pairs, including removals and swaps.
      const names = [...new Set([...Object.keys(base.assemblies), ...Object.keys(head.assemblies)])].sort();
      const sameScope = names.every(
        (name) => Object.hasOwn(base.assemblies, name) && Object.hasOwn(head.assemblies, name)
      );

      const measuredValue = (value) => (value ? `${percent(value)} (${counter(value)})` : "not measured");

      const row = (name, before, after, reason = null) => {
        const first = pick(before, current.metric);
        const second = pick(after, current.metric);

        // WHY: Subtracting rounded percentages can show a change of 0.01 where there is none. Keep the
        // numeric column nullable for sorting and exports and put the reason in its own column.
        const change =
          !reason && first && second && first.percent !== null && second.percent !== null
            ? second.percent - first.percent
            : null;

        return {
          cells: [name, measuredValue(first), measuredValue(second), points(change), reason ?? ""],
          sort: [name, first?.percent ?? null, second?.percent ?? null, change, reason],
        };
      };

      page.append(
        table(
          ["Assembly", base.tag, head.tag, "Change", "Reason"],
          [
            row("All policy assemblies", base, head, sameScope ? null : "Different assemblies"),
            ...names.map((name) => row(name, base.assemblies[name], head.assemblies[name])),
          ],
          { name: `comparison-${base.tag}-${head.tag}` }
        )
      );

      if (lines.length > 1 && base.line !== head.line) {
        page.append(
          el("p", {
            class: "qd-note",
            text: `These releases belong to different lines (${base.line} and ${head.line}).`,
          })
        );
      }
    }

    page.append(
      el("h2", { text: "Patch coverage" }),
      el("p", {
        class: "qd-note",
        text: "Patch coverage is the coverage of the lines a pull request adds. It is measured and enforced in the coverage check of each pull request and shown in that check's log; a release has no patch, so this site holds no patch history.",
      }),
      el("p", {}, link("Pull request checks of this repository", `https://github.com/${catalog.repository}/actions`))
    );
  },

  async source(catalog, current, page) {
    const tag = current.release ?? catalog.documentationTag;
    page.append(el("div", { class: "qd-controls" }, releasePicker(catalog, tag)));

    const summary = await summaryOf(catalog, tag);

    if (!summary) {
      page.append(missing(tag));
      return;
    }

    const assembly = summary.assemblies.find((item) => String(item.id) === current.assembly) ?? summary.assemblies[0];
    const detail = await load(`releases/${tag}/${assembly.id}.json`);
    const entry = detail.classes.find((item) => String(item.id) === current.class) ?? detail.classes[0];

    const controls = el("div", { class: "qd-controls" }, [
      select(
        "Assembly",
        summary.assemblies.map((item) => [String(item.id), item.name]),
        String(assembly.id),
        (value) => navigate({ assembly: value, class: null, file: null })
      ),
      select(
        "Class",
        detail.classes.map((item) => [String(item.id), item.name]),
        entry ? String(entry.id) : "",
        (value) => navigate({ class: value, file: null })
      ),
    ]);

    page.append(controls);

    if (!entry) {
      page.append(el("p", { class: "qd-note", text: "This assembly has no measured class." }));
      return;
    }

    const file = entry.files.find((item) => item.sourceId === current.file) ?? entry.files[0];
    const source = detail.sources.find((item) => item.id === file.sourceId);

    controls.append(
      select(
        "File",
        entry.files.map((item) => {
          const found = detail.sources.find((candidate) => candidate.id === item.sourceId);

          return [item.sourceId, found.path ?? `not a file of the commit (${item.sourceId})`];
        }),
        file.sourceId,
        (value) => navigate({ file: value })
      ),
      el("label", { class: "qd-control" }, [
        el("input", {
          type: "checkbox",
          checked: current.uncovered === "1",
          on: { change: (event) => navigate({ uncovered: event.target.checked ? "1" : null }) },
        }),
        el("span", { text: "Only uncovered and partly covered lines" }),
      ])
    );

    let text = null;

    if (catalog.sourceText && source.blob) {
      // WHY: A source file without a published text still shows its measured lines; the text is an addition.
      text = await load(`sources/${source.blob}.json`).then(
        (value) => value.lines,
        () => null
      );
    }

    const blobUrl = source.path
      ? `https://github.com/${catalog.repository}/blob/${summary.identity.commit}/${source.path.split("/").map(encodeURIComponent).join("/")}`
      : null;

    if (blobUrl) {
      page.append(el("p", {}, link(`${source.path} at ${summary.identity.commit.slice(0, 12)}`, blobUrl)));
    }

    const status = (line) => (line[1] === 0 ? "uncovered" : line[3] > 0 && line[2] < line[3] ? "partial" : "covered");
    const labels = { covered: "covered", uncovered: "not covered", partial: "branches partly covered" };
    const rows = file.lines.filter((line) => current.uncovered !== "1" || status(line) !== "covered");

    // WHY: Only measured lines are listed with a status. A line between them is not instrumented (a comment, a
    // brace, a declaration); it is shown without a status when the text is published, never as covered.
    const measured = new Map(file.lines.map((line) => [line[0], line]));
    const numbers = text && current.uncovered !== "1" ? text.map((_, index) => index + 1) : rows.map((line) => line[0]);

    page.append(
      el(
        "div",
        { class: "qd-table qd-source" },
        el("table", {}, [
          el(
            "thead",
            {},
            el(
              "tr",
              {},
              ["Line", "Status", "Branches", text ? "Source" : ""].map((header) =>
                el("th", { scope: "col", text: header })
              )
            )
          ),
          el(
            "tbody",
            {},
            numbers.map((number) => {
              const line = measured.get(number);
              const kind = line ? status(line) : "none";

              return el("tr", { class: `qd-${kind}`, id: `L${number}` }, [
                el(
                  "td",
                  {},
                  blobUrl ? link(String(number), `${blobUrl}#L${number}`) : document.createTextNode(String(number))
                ),
                el("td", { text: line ? labels[kind] : "" }),
                el("td", { text: line && line[3] > 0 ? `${line[2]}/${line[3]}` : "" }),
                el("td", { class: "qd-code", text: text ? (text[number - 1] ?? "") : "" }),
              ]);
            })
          ),
        ])
      )
    );

    if (!text) {
      page.append(
        el("p", {
          class: "qd-note",
          text: catalog.sourceText
            ? "The text of this file is not published here; the line numbers link to it on GitHub."
            : "This repository does not publish source text here; the line numbers link to the file on GitHub.",
        })
      );
    }
  },

  async tests(catalog, current, page) {
    const tag = current.release ?? catalog.documentationTag;
    page.append(el("div", { class: "qd-controls" }, releasePicker(catalog, tag)));

    const summary = await summaryOf(catalog, tag);

    if (!summary) {
      page.append(missing(tag));
    } else {
      // WHY: A project runs once per database engine or target, so a sum over its runs reads as a number of tests
      // that no run has. Each run gets its own row; evidence written before 0.8.5 holds only the sum, and its
      // row says so.
      page.append(
        el("p", {
          class: "qd-note",
          text: "One row per run of a test project. A release is qualified only when no test failed, so there is no failed column.",
        })
      );

      // WHY: A run is named by its artifact. The result file is added only where a project has two files in one
      // artifact, since the file names repeat from run to run and would only widen the table.
      const runName = (item, entry) =>
        item.results.filter((other) => other.run === entry.run).length > 1 ? `${entry.run} (${entry.file})` : entry.run;

      const rows = summary.tests.flatMap((item) =>
        item.results.every((entry) => "run" in entry)
          ? item.results.map((entry) => ({
              cells: [item.assembly, runName(item, entry), String(entry.passed), String(entry.skipped)],
              sort: [item.assembly, runName(item, entry), entry.passed, entry.skipped],
            }))
          : [
              {
                cells: [
                  item.assembly,
                  `sum of ${item.results.length} run(s)`,
                  String(item.passed),
                  String(item.skipped),
                ],
                sort: [item.assembly, "", item.passed, item.skipped],
              },
            ]
      );

      page.append(table(["Test project", "Run", "Passed", "Skipped"], rows, { name: `tests-${tag}`, sort: null }));

      const palette = colors();

      // WHY: One bar per row of the table, so the chart shows the runs and never a sum over them where the runs
      // are recorded.
      // WHY: The axis names the run alone; with the project in front the labels leave no room for the bars.
      const bars = [...rows].reverse();

      page.append(el("h2", { text: "Passed and skipped tests per run" }));

      chart(page, "Passed and skipped tests per run", {
        legend: { textStyle: { color: palette.text } },
        grid: { left: 8, right: 24, top: 32, bottom: 8, containLabel: true },
        xAxis: { type: "value" },
        yAxis: { type: "category", data: bars.map((row) => row.cells[1]) },

        series: [
          { name: "Passed", type: "bar", stack: "results", color: palette.high, data: bars.map((row) => row.sort[2]) },
          { name: "Skipped", type: "bar", stack: "results", color: palette.none, data: bars.map((row) => row.sort[3]) },
        ],
        tooltip: { trigger: "axis" },
      });
    }

    const releases = visible(catalog, current);

    page.append(el("h2", { text: "Test runs per release" }));

    chart(
      page,
      "Test runs per release",
      {
        grid: { left: 8, right: 24, top: 16, bottom: 8, containLabel: true },
        xAxis: { type: "category", data: releases.map((release) => release.tag) },
        yAxis: { type: "value" },

        series: [
          {
            type: "line",
            color: colors().line,
            connectNulls: false,
            data: releases.map((release) => (release.tests ? release.tests.runs : null)),
          },
        ],
        tooltip: { trigger: "axis" },
      },
      (point) => navigate({ release: releases[point.dataIndex].tag })
    );
  },

  async gates(catalog, current, page) {
    const tag = current.release ?? catalog.documentationTag;
    page.append(el("div", { class: "qd-controls" }, releasePicker(catalog, tag)));

    const summary = await summaryOf(catalog, tag);

    if (!summary) {
      page.append(missing(tag));
      return;
    }

    const kinds = {
      "protected-check": "pull request check of the qualified tree",
      "candidate-produced": "job of the release run",
    };

    page.append(
      el("h2", { text: "Gates" }),
      table(
        ["Gate", "Proven by", "Result"],
        summary.gates.map((gate) => ({
          cells: [gate.name, kinds[gate.kind], "passed"],
          sort: [gate.name, gate.kind, "passed"],
        })),
        { name: `gates-${tag}` }
      )
    );

    const thresholds = [
      ...summary.assemblies.map((item) => ({ ...item, label: item.name })),
      ...summary.criticalClasses.map((item) => ({ ...item, label: `${item.class} (critical class)` })),
    ];

    page.append(
      el("h2", { text: "Coverage policy of this release" }),
      table(
        ["Scope", "Line floor", "Line coverage", "Branch floor", "Branch coverage", "Result"],
        thresholds.map((item) => ({
          cells: [
            item.label,
            `${item.minimumLinePercent}%`,
            percent(item.lines),
            item.minimumBranchPercent === null ? "no branches allowed" : `${item.minimumBranchPercent}%`,
            percent(item.branches),
            item.status,
          ],
          sort: [
            item.label,
            item.minimumLinePercent,
            item.lines.percent,
            item.minimumBranchPercent,
            item.branches.percent,
            item.status,
          ],
        })),
        { name: `policy-${tag}` }
      )
    );

    const block = (value, names) =>
      value === null ? "not enforced, reported only" : names.map(([key, label]) => `${label} ${value[key]}`).join(", ");

    page.append(
      el("dl", { class: "qd-facts" }, [
        el("dt", { text: "Patch coverage floor" }),
        el("dd", {
          text: block(summary.policy.patch, [
            ["minimumLinePercent", "lines"],
            ["minimumBranchPercent", "branches"],
          ]),
        }),

        el("dt", { text: "Allowed drop against the previous release" }),
        el("dd", {
          text: block(summary.policy.regression, [
            ["maximumLineDropPercentagePoints", "lines"],
            ["maximumBranchDropPercentagePoints", "branches"],
          ]),
        }),
      ])
    );

    const identity = summary.identity;
    const run = `https://github.com/${catalog.repository}/actions/runs/${identity.runId}`;

    page.append(
      el("h2", { text: "Provenance" }),
      el("dl", { class: "qd-facts" }, [
        el("dt", { text: "Commit" }),
        el("dd", {}, link(identity.commit, commitUrl(catalog, identity.commit))),

        el("dt", { text: "Tree" }),
        el("dd", { text: identity.tree }),

        el("dt", { text: "Release run" }),
        el(
          "dd",
          {},
          link(
            `${identity.runId}, measured in attempt ${identity.runAttempt}, qualified in attempt ${identity.qualificationAttempt}`,
            run
          )
        ),

        el("dt", { text: "Measured" }),
        el("dd", { text: identity.measuredAt }),

        el("dt", { text: "Tools" }),
        el(
          "dd",
          {},
          link(
            `${identity.workflowRepository} at ${identity.workflowCommit.slice(0, 12)}`,
            `https://github.com/${identity.workflowRepository}/tree/${identity.workflowCommit}`
          )
        ),

        el("dt", { text: "Merge rule" }),
        el("dd", { text: summary.provenance.aggregation }),

        el("dt", { text: "candidate.json" }),
        el("dd", { class: "qd-digest", text: `sha256:${summary.provenance.manifestSha256}` }),

        ...Object.entries(summary.provenance.evidence).flatMap(([name, digest]) => [
          el("dt", {}, link(name, `https://github.com/${catalog.repository}/releases/download/${tag}/${name}`)),
          el("dd", { class: "qd-digest", text: `sha256:${digest}` }),
        ]),

        el("dt", { text: "Coverage policy file" }),
        el("dd", { class: "qd-digest", text: `sha256:${summary.provenance.policySha256}` }),
      ]),
      el("h3", { text: "Coverage reports" }),
      table(
        ["Report", "SHA-256"],
        summary.provenance.reports.map((report) => ({
          cells: [report.file, report.sha256],
          sort: [report.file, report.sha256],
        })),
        { name: `reports-${tag}` }
      )
    );
  },
};

async function render() {
  // WHY: A slow answer for an earlier selection must not overwrite the page of a later one.
  const current = ++generation;
  const page = el("div", { class: "qd-view" });
  pending.set(page, []);

  let status = "Loading the quality data.";

  try {
    const catalog = await load("catalog.json");
    const selected = state();

    if (selected.release && !catalog.releases.some((release) => release.tag === selected.release)) {
      page.append(
        el("p", {
          class: "qd-note",
          text: `This site has no release ${selected.release}; showing ${catalog.documentationTag}.`,
        })
      );
      selected.release = null;
    }

    await views[view](catalog, selected, page);
    status = "";
  } catch (error) {
    page.append(
      el("p", { class: "qd-error", role: "alert", text: `The quality data could not be loaded: ${error.message}` })
    );
    status = "The quality data could not be loaded.";
  }

  if (current !== generation) {
    return;
  }

  clearCharts();
  root.querySelector(".qd-view")?.remove();
  root.querySelector(".qd-status").textContent = status;

  // WHY: The static table shows the documentation release for readers without JavaScript; the interactive view
  // replaces it once it has loaded, and stays in place if loading failed.
  root.querySelector(".qd-static").hidden = status === "";
  root.querySelector(".qd-release").hidden = status === "";

  root.append(page);
  draw(page);
}

root.append(el("p", { class: "qd-status", role: "status", "aria-live": "polite" }));
render();
