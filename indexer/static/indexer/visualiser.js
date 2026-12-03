// Radial view of a project's community hierarchy. The layout comes from the
// server (indexer/model_utils/radial_layout.py); this file only draws it and
// handles clicks. Plain JS, no build step.
(() => {
  "use strict";

  const SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"];
  const INK = "#0b0b0b"; // centre node
  const INK2 = "#52514e"; // communities above the groups
  const MUTED = "#a3a29c"; // "other" groups, and edges from the centre
  const SURFACE = "#fcfcfb"; // background and node outlines
  const HIGHLIGHT = "#e34948";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const CLICK_DELAY_MS = 220;

  const dataUrl = JSON.parse(document.getElementById("visualiser-data-url").textContent);
  const svg = document.getElementById("visualiser-svg");
  const crumbs = document.getElementById("visualiser-crumbs");
  const note = document.getElementById("visualiser-note");
  const legend = document.getElementById("visualiser-legend");
  const panel = document.getElementById("visualiser-panel");
  const zoomOutButton = document.getElementById("visualiser-zoom-out");

  let data = null;
  let nodesById = new Map();
  let childrenById = new Map();
  let elements = new Map(); // id -> {circle, line}
  let marker = null;
  let clickTimer = null;

  // --- Loading -------------------------------------------------------------

  // Zooming in on a community makes it the centre: the server lays out its
  // subtree as if it were the root, and everything outside it is dropped. With
  // showCentre, the description box opens on the new centre.
  async function load(rootId, showCentre = false) {
    svg.classList.add("loading");
    const url = rootId === null ? dataUrl : `${dataUrl}?root=${encodeURIComponent(rootId)}`;
    try {
      const response = await fetch(url, { credentials: "same-origin" });
      if (!response.ok) {
        note.textContent = `Could not load the graph (${response.status})`;
        return;
      }
      render(await response.json());
      if (showCentre) showPanel(nodesById.get(data.centre));
    } catch (error) {
      note.textContent = "Could not load the graph (network error)";
    } finally {
      svg.classList.remove("loading");
    }
  }

  // --- Drawing -------------------------------------------------------------

  function colourOf(node) {
    if (node.id === data.centre) return INK;
    if (node.group !== null) return SERIES[node.group];
    if (node.other) return MUTED;
    return INK2;
  }

  function radiusOf(node) {
    if (node.id === data.centre) return 0.022;
    if (node.is_leaf) return 0.006;
    if (node.depth === 1) return 0.016;
    if (node.depth === 2) return 0.013;
    return 0.009;
  }

  function svgElement(tag, attributes) {
    const element = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    return element;
  }

  function render(newData) {
    data = newData;
    nodesById = new Map(data.nodes.map((node) => [node.id, node]));
    childrenById = new Map();
    for (const node of data.nodes) {
      if (node.id === data.centre) continue;
      if (!childrenById.has(node.parent)) childrenById.set(node.parent, []);
      childrenById.get(node.parent).push(node.id);
    }
    elements = new Map();
    marker = null;
    panel.hidden = true;

    svg.replaceChildren();
    const edgeLayer = svgElement("g", {});
    const nodeLayer = svgElement("g", {});
    svg.append(edgeLayer, nodeLayer);

    for (const node of data.nodes) {
      const entry = { circle: null, line: null };
      if (node.id !== data.centre) {
        const parent = nodesById.get(node.parent);
        entry.line = svgElement("line", {
          x1: parent.x,
          y1: parent.y,
          x2: node.x,
          y2: node.y,
          stroke: node.parent === data.centre ? MUTED : colourOf(node),
          "stroke-width": 0.003,
          "stroke-opacity": 0.55,
        });
        edgeLayer.append(entry.line);
      }
      elements.set(node.id, entry);
    }

    // Leaves first, then communities from smallest to largest, so big nodes stay on top
    const drawOrder = data.nodes.slice().sort((a, b) => radiusOf(a) - radiusOf(b));
    for (const node of drawOrder) {
      const circle = svgElement("circle", {
        cx: node.x,
        cy: node.y,
        r: radiusOf(node),
        fill: colourOf(node),
        stroke: SURFACE,
        "stroke-width": 0.002,
      });
      const title = svgElement("title", {});
      title.textContent = node.name;
      circle.append(title);
      circle.dataset.id = String(node.id);
      nodeLayer.append(circle);
      elements.get(node.id).circle = circle;
    }

    renderCrumbs();
    renderLegend();
    note.textContent =
      data.node_shown < data.node_total
        ? `Showing ${data.node_shown.toLocaleString()} of ${data.node_total.toLocaleString()} nodes: each community draws only its biggest children. Double-click a community to see more of it.`
        : "";
  }

  function renderCrumbs() {
    zoomOutButton.disabled = data.breadcrumb.length < 2;
    crumbs.replaceChildren();
    data.breadcrumb.forEach((item, index) => {
      if (index > 0) {
        const sep = document.createElement("span");
        sep.className = "sep";
        sep.textContent = "›";
        crumbs.append(sep);
      }
      const isCurrent = index === data.breadcrumb.length - 1;
      const element = document.createElement(isCurrent ? "strong" : "a");
      element.textContent = item.name;
      if (!isCurrent) element.addEventListener("click", () => load(index === 0 ? null : item.id));
      crumbs.append(element);
    });
  }

  function renderLegend() {
    legend.replaceChildren();
    for (const group of data.groups) {
      const entry = legendEntry(SERIES[group.index], `${group.name} (${group.leaf_count.toLocaleString()})`);
      entry.addEventListener("mouseenter", () =>
        applyFade(new Set(data.nodes.filter((n) => n.group === group.index).map((n) => n.id)))
      );
      entry.addEventListener("mouseleave", () => applyFade(null));
      onClicks(entry, () => select(group.node), () => zoomIn(group.node));
      legend.append(entry);
    }
    if (data.other) {
      const { group_count, leaf_count } = data.other;
      const entry = legendEntry(
        MUTED,
        `Other (${group_count} groups, ${leaf_count.toLocaleString()} entities)`
      );
      entry.classList.add("other");
      entry.addEventListener("mouseenter", () =>
        applyFade(new Set(data.nodes.filter((n) => n.other).map((n) => n.id)))
      );
      entry.addEventListener("mouseleave", () => applyFade(null));
      legend.append(entry);
    }
  }

  function legendEntry(colour, text) {
    const entry = document.createElement("div");
    entry.className = "entry";
    const dot = document.createElement("span");
    dot.className = "dot";
    dot.style.background = colour;
    const label = document.createElement("span");
    label.textContent = text;
    entry.append(dot, label);
    return entry;
  }

  // --- Selection -----------------------------------------------------------

  function applyFade(keep) {
    for (const [id, { circle, line }] of elements) {
      const faded = keep !== null && !keep.has(id);
      circle.classList.toggle("faded", faded);
      if (line) line.classList.toggle("faded", faded);
    }
  }

  // Single click: describe the node and ring it (the centre needs no ring)
  function select(id) {
    const node = nodesById.get(id);
    if (!node) return;
    clearMarker();
    if (id !== data.centre) {
      marker = svgElement("circle", {
        cx: node.x,
        cy: node.y,
        r: radiusOf(node) + 0.006,
        fill: "none",
        stroke: HIGHLIGHT,
        "stroke-width": 0.004,
        "pointer-events": "none",
      });
      svg.append(marker);
    }
    showPanel(node);
  }

  // Double click on a community: make it the centre. On the centre itself, go up
  function zoomIn(id) {
    const node = nodesById.get(id);
    if (!node) return;
    if (id === data.centre) zoomOut();
    else if (!node.is_leaf) load(id, true);
  }

  // Up one level: the centre's parent, from the breadcrumb
  function zoomOut() {
    const crumbsList = data.breadcrumb;
    if (crumbsList.length < 2) return;
    const index = crumbsList.length - 2;
    load(index === 0 ? null : crumbsList[index].id);
  }

  function clearMarker() {
    if (marker) marker.remove();
    marker = null;
  }

  function closePanel() {
    clearMarker();
    panel.hidden = true;
  }

  function showPanel(node) {
    panel.querySelector("h2").textContent = node.name;
    let meta;
    if (node.type === "root") meta = "Root";
    else if (node.type === "higher_level_entity") meta = `Community · L${node.level}`;
    else meta = `${node.type} · L${node.level}`;
    if (!node.is_leaf) meta += ` · ${node.leaf_count.toLocaleString()} entities`;
    if (node.hidden_children > 0) {
      const drawn = (childrenById.get(node.id) || []).length;
      meta += ` · showing ${drawn} of ${drawn + node.hidden_children} children`;
    }
    panel.querySelector(".meta").textContent = meta;
    panel.querySelector(".description").textContent = node.description || "No description.";
    panel.hidden = false;
  }

  // --- Events --------------------------------------------------------------

  function nodeIdFromEvent(event) {
    const circle = event.target.closest("circle[data-id]");
    if (!circle) return undefined;
    return circle.dataset.id === "null" ? null : Number(circle.dataset.id);
  }

  // The browser fires click twice before dblclick, so wait before acting on a
  // click and drop it if a double-click arrives.
  function onClicks(element, single, double) {
    element.addEventListener("click", (event) => {
      clearTimeout(clickTimer);
      clickTimer = setTimeout(() => single(event), CLICK_DELAY_MS);
    });
    element.addEventListener("dblclick", (event) => {
      clearTimeout(clickTimer);
      double(event);
    });
  }

  onClicks(
    svg,
    (event) => {
      const id = nodeIdFromEvent(event);
      if (id === undefined) closePanel();
      else select(id);
    },
    (event) => {
      const id = nodeIdFromEvent(event);
      if (id === undefined) zoomOut();
      else zoomIn(id);
    }
  );

  zoomOutButton.addEventListener("click", zoomOut);
  panel.querySelector(".close").addEventListener("click", closePanel);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closePanel();
  });

  load(null);
})();
