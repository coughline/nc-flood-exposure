import * as maplibregl from "./vendor/maplibre-gl.mjs";

// Strictest first. "mark" colors buildings; "fill" shades the zone itself.
const TIERS = [
  { id: "floodway", label: "Floodway (part of the 1% zone)", mark: "#0b2f45", fill: "#9fc0d1" },
  { id: "pct1", label: "Rest of the 1% annual chance zone", mark: "#1b6c9c", fill: "#c5dbe6" },
  { id: "pct02", label: "0.2% annual chance zone", mark: "#cf7a24", fill: "#efd6b8" },
  { id: "future", label: "1% zone under future conditions", mark: "#3aa083", fill: "#c6e2d7" },
];
const UNEXPOSED = "#c9c7bb";
const OUTLINE_ZOOM = 14; // dots below this zoom, building outlines above it
const SOURCES = { "OpenStreetMap": "OpenStreetMap", "Microsoft ML Buildings": "Microsoft",
  "Esri Community Maps": "Esri Community Maps" };

const $ = id => document.getElementById(id);
const number = value => Number(value).toLocaleString("en-US");
const byTier = (key, other) =>
  ["match", ["get", "tier"], ...TIERS.flatMap(t => [t.id, t[key]]), other];
const getJson = async url => {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${url}: ${response.status}`);
  return response.json();
};

function fillSummary(summary) {
  $("headline").textContent = number(summary.headline);
  $("total").textContent = number(summary.total);
  $("share").textContent = `${(100 * summary.headline / summary.total).toFixed(2)}%`;
  $("release").textContent = summary.overture_release;
  $("flood-date").textContent = summary.flood_download_date;
  $("legend").replaceChildren(...TIERS.map(tier => {
    const item = document.createElement("li"), label = document.createElement("label");
    const box = document.createElement("input"), swatch = document.createElement("span");
    const name = document.createElement("span"), count = document.createElement("span");
    Object.assign(box, { type: "checkbox", checked: true, value: tier.id });
    swatch.className = "swatch";
    swatch.style.background = tier.mark;
    name.textContent = tier.label;
    count.className = "count";
    count.textContent = number(summary.counts[tier.id]);
    label.append(box, swatch, name, count);
    item.append(label);
    return item;
  }));
}

function popupContent(p) {
  const tier = TIERS.find(t => t.id === p.tier);
  const box = document.createElement("div");
  const title = document.createElement("h3"), list = document.createElement("dl");
  title.textContent = tier ? tier.label : "Not counted as exposed";
  const rows = [];
  if (p.share_pct > 0) rows.push(["Footprint in the zone", `${p.share_pct}%${tier ? "" : " (under 10%)"}`]);
  rows.push(["Ground elevation", `${number(p.ground_ft)} ft`]);
  rows.push(["Footprint", `${number(p.sqft)} sq ft`]);
  if (p.label) rows.push(["Labeled as", p.label.replaceAll("_", " ")]);
  rows.push(["Outline from", SOURCES[p.source] || p.source]);
  for (const [term, value] of rows) {
    const row = document.createElement("div");
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = term;
    dd.textContent = value;
    row.append(dt, dd);
    list.append(row);
  }
  box.append(title, list);
  return box;
}

function addLayers(map, county) {
  const tiles = name => ({ type: "vector", url: `pmtiles://${new URL(`layers/${name}.pmtiles`, location.href)}` });
  map.addSource("zones", tiles("zones"));
  map.addSource("buildings", tiles("buildings"));
  map.addSource("exposed", { type: "geojson", data: "layers/exposed.geojson" });
  map.addSource("county", { type: "geojson", data: county });

  const labels = map.getStyle().layers.find(l => l.type === "symbol")?.id;
  const roads = map.getStyle().layers.find(l => l.id.startsWith("tunnel_"))?.id || labels;
  map.addLayer({ id: "zones", type: "fill", source: "zones", "source-layer": "zones",
    paint: { "fill-color": byTier("fill", "transparent"), "fill-antialias": false } }, roads);
  map.addLayer({ id: "county", type: "line", source: "county",
    paint: { "line-color": "#55574f", "line-width": 1.5 } }, labels);
  map.addLayer({ id: "buildings", type: "fill", source: "buildings", "source-layer": "buildings",
    minzoom: OUTLINE_ZOOM, paint: { "fill-color": byTier("mark", UNEXPOSED) } }, labels);
  map.addLayer({ id: "exposed", type: "circle", source: "exposed", maxzoom: OUTLINE_ZOOM,
    layout: { "circle-sort-key": ["match", ["get", "tier"],
      ...TIERS.flatMap((t, i) => [t.id, TIERS.length - i]), 0] },
    paint: { "circle-color": byTier("mark", UNEXPOSED),
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 2.5, 11, 4, 14, 6.5],
      "circle-stroke-color": "#f7f6f1", "circle-stroke-width": 1 } });
}

function connectControls(map) {
  $("legend").onchange = () => {
    const on = [...$("legend").querySelectorAll("input:checked")].map(i => i.value);
    const visible = ["in", ["get", "tier"], ["literal", on]];
    map.setFilter("exposed", visible);
    // Outlines stay on the map when a tier is off, in the unexposed gray.
    map.setPaintProperty("buildings", "fill-color",
      ["case", visible, byTier("mark", UNEXPOSED), UNEXPOSED]);
  };
  $("zones").onchange = e =>
    map.setLayoutProperty("zones", "visibility", e.target.checked ? "visible" : "none");

  map.on("click", "exposed", e =>
    map.easeTo({ center: e.features[0].geometry.coordinates, zoom: 16.5 }));
  map.on("click", "buildings", e =>
    new maplibregl.Popup({ maxWidth: "300px" }).setLngLat(e.lngLat)
      .setDOMContent(popupContent(e.features[0].properties)).addTo(map));
  for (const layer of ["exposed", "buildings"]) {
    map.on("mouseenter", layer, () => { map.getCanvas().style.cursor = "pointer"; });
    map.on("mouseleave", layer, () => { map.getCanvas().style.cursor = ""; });
  }
}

async function start() {
  const [summary, county, style] = await Promise.all([
    getJson("layers/summary.json"), getJson("layers/county.geojson"),
    getJson("https://tiles.openfreemap.org/styles/positron")]);
  fillSummary(summary);

  // Warm the basemap to match the page, and drop its buildings in favor of ours.
  style.layers = style.layers.filter(l => l["source-layer"] !== "building");
  const background = style.layers.find(l => l.type === "background");
  if (background) background.paint = { "background-color": "#f2f1ea" };

  const bounds = new maplibregl.LngLatBounds();
  const extend = c => typeof c[0] === "number" ? bounds.extend(c) : c.forEach(extend);
  extend(county.features[0].geometry.coordinates);

  maplibregl.addProtocol("pmtiles", new pmtiles.Protocol().tile);
  const map = new maplibregl.Map({ container: "map", style, bounds,
    fitBoundsOptions: { padding: 24 }, minZoom: 7, maxZoom: 19, hash: true,
    dragRotate: false, pitchWithRotate: false,
    // On phones, one finger scrolls the page and two fingers move the map.
    cooperativeGestures: matchMedia("(max-width: 800px)").matches });
  map.touchZoomRotate.disableRotation();
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }));
  map.addControl(new maplibregl.ScaleControl({ unit: "imperial" }));
  map.on("load", () => { addLayers(map, county); connectControls(map); });
}

start().catch(error => {
  console.error(error);
  $("message").textContent = "The map didn’t load. Check your connection and reload the page.";
});
