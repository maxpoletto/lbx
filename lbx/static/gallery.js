"use strict";
document.documentElement.classList.add("js");
const $ = (id) => document.getElementById(id);
let toastTimer;
function toast(message) {
  const element = $("toast");
  element.textContent = message;
  element.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { element.hidden = true; }, 3200);
}

function closeMenus(event) {
  for (const menu of document.querySelectorAll(".main-nav details[open]")) {
    if (!menu.contains(event.target)) menu.open = false;
  }
}
document.addEventListener("click", closeMenus);
document.addEventListener("focusin", closeMenus);
document.addEventListener("keydown", (event) => {
  if (event.key === "/" && !event.target.closest("input, textarea, select") && !$("lightbox")?.open) {
    const search = $("search");
    if (search) { event.preventDefault(); search.focus(); }
  }
  if (event.key === "Escape") {
    const menu = document.querySelector(".main-nav details[open]");
    if (menu) {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  }
});

function setupSearch(input) {
  const {collections, tags} = JSON.parse($("search-data").textContent);
  const list = $("suggestions");
  const lang = input.form.elements.namedItem("lang");
  const fold = text => text.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
  const entries = [
    ...collections.map(([title, path]) => ({title, path, kind: "Collection"})),
    ...tags.map(title => ({title, kind: "Tag"})),
  ];
  for (const entry of entries) entry.key = fold(entry.title);
  let active = -1;

  function dismiss() {
    list.hidden = true;
    list.replaceChildren();
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  }

  function suggest() {
    dismiss();
    const query = fold(input.value.trim());
    if (!query) return;
    // Keep both kinds in reach even if many collections have the same prefix.
    const matches = entries.filter(item => item.key.includes(query));
    const rank = item => item.key === query ? -1 : item.key.indexOf(query);
    matches.sort((a, b) => rank(a) - rank(b));
    const results = matches.slice(0, 8);
    if (results.length && results.every(item => item.kind === results[0].kind)) {
      const other = matches.find(item => item.kind !== results[0].kind);
      if (other) results[results.length - 1] = other;
    }
    for (const {title, path, kind} of results) {
      const target = new URL(path || input.form.action, location.origin);
      if (!path) target.searchParams.set("tag", title);
      if (lang) target.searchParams.set("lang", lang.value);
      const option = document.createElement("a");
      option.href = target.href;
      option.id = "suggestion-" + list.childElementCount;
      option.tabIndex = -1;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.textContent = title;
      const label = document.createElement("span");
      label.textContent = kind;
      option.append(label);
      list.append(option);
    }
    list.hidden = !list.childElementCount;
    input.setAttribute("aria-expanded", String(!list.hidden));
  }

  input.addEventListener("input", suggest);
  input.addEventListener("focus", suggest);
  input.addEventListener("blur", dismiss);
  // Keep focus on the combobox until the chosen link receives its click.
  list.addEventListener("mousedown", event => event.preventDefault());
  input.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      dismiss();
    } else if (event.key === "Enter" && active >= 0) {
      event.preventDefault();
      list.children[active].click();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (list.hidden) suggest();
      if (list.hidden) return;
      event.preventDefault();
      const count = list.childElementCount;
      if (active >= 0) list.children[active].setAttribute("aria-selected", "false");
      active = event.key === "ArrowDown" ? (active + 1) % count : (active <= 0 ? count : active) - 1;
      const option = list.children[active];
      option.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", option.id);
      option.scrollIntoView({block: "nearest"});
    }
  });
}
if ($("search")) setupSearch($("search"));

$("sort")?.addEventListener("change", (event) => event.target.form.requestSubmit());
const density = $("density-toggle");
const grid = $("photo-grid");
function sizeGrid() {
  // Use the fewest equal columns that fit the width limit, plus one in compact mode.
  const gap = parseFloat(getComputedStyle(grid).columnGap);
  const columns = Math.max(2, Math.ceil((grid.clientWidth + gap) / (Number(grid.dataset.thumbnailSize) + gap)));
  const count = columns + Number(grid.classList.contains("compact"));
  grid.style.gridTemplateColumns = `repeat(${count}, minmax(0, 1fr))`;
}
if (grid && "ResizeObserver" in window) new ResizeObserver(sizeGrid).observe(grid);
function setDensity(compact) {
  if (!grid) return;
  grid.classList.toggle("compact", compact);
  sizeGrid();
  density?.setAttribute("aria-pressed", String(compact));
}
try { setDensity(localStorage.getItem("lbx-compact") === "true"); } catch { /* Storage is optional. */ }
if (grid) density.addEventListener("click", () => {
  const compact = !grid.classList.contains("compact");
  setDensity(compact);
  try { localStorage.setItem("lbx-compact", String(compact)); } catch { /* Private browsing. */ }
});

const dataElement = $("photo-data");
if (dataElement && typeof HTMLDialogElement !== "undefined") {
  const data = JSON.parse(dataElement.textContent);
  const photos = data.photos;
  const dialog = $("lightbox");
  let index = 0;
  let previousFocus;
  let touchStart;
  const image = $("lightbox-image");
  const label = $("lightbox-label");

  function cleanBase() {
    const result = new URL(data.base, location.origin);
    const current = new URL(location.href);
    for (const key of ["q", "tag", "lang"]) {
      if (current.searchParams.has(key)) result.searchParams.set(key, current.searchParams.get(key));
    }
    if (data.page > 1) result.searchParams.set("page", data.page);
    if (data.sort) result.searchParams.set("sort", data.sort);
    return result.pathname + result.search;
  }

  function detail(label, value) {
    if (!value) return;
    const term = document.createElement("dt");
    term.textContent = label;
    const definition = document.createElement("dd");
    definition.textContent = String(value);
    $("details-list").append(term, definition);
  }

  function show(next, updateURL = true) {
    index = next;
    const photo = photos[index];
    image.classList.add("loading");
    image.src = photo.image + "?size=large";
    image.alt = photo.has_title ? photo.title : "Photograph " + photo.number;
    image.onload = () => image.classList.remove("loading");
    image.onerror = () => { image.classList.remove("loading"); toast("The photograph couldn’t load. Try opening it again."); };
    $("lightbox-title").textContent = photo.has_title && photo.title !== photo.caption ? photo.title : "";
    $("lightbox-caption").textContent = photo.has_caption ? photo.caption : "";
    label.hidden = !photo.has_title && !photo.has_caption;
    label.scrollTop = 0;
    $("lightbox-counter").textContent = String(photo.number).padStart(2, "0") + " / " + String(data.total).padStart(2, "0");
    $("download-photo").href = photo.image + "?size=original&download=1";
    $("previous-photo").disabled = index === 0 && data.page === 1;
    $("next-photo").disabled = index === photos.length - 1 && data.page === data.pages;
    $("details-name").textContent = photo.filename;
    $("details-list").replaceChildren();
    const meta = photo.metadata;
    if (photo.has_title) detail("Photograph", photo.title);
    detail("Date taken", meta.taken?.replace("T", " · "));
    detail("Camera", meta.camera);
    detail("Lens", meta.lens);
    detail("Dimensions", meta.width + " × " + meta.height);
    detail("Aperture", meta.aperture ? "ƒ/" + meta.aperture : null);
    detail("Exposure", meta.exposure ? (meta.exposure < 1 ? "1/" + Math.round(1 / meta.exposure) : meta.exposure) + " s" : null);
    detail("ISO", meta.iso);
    detail("Focal length", meta.focal_length ? meta.focal_length + " mm" : null);
    $("details-tags").replaceChildren();
    for (const tag of photo.tags) {
      const link = document.createElement("a");
      link.href = "/_/search?tag=" + encodeURIComponent(tag);
      link.textContent = tag;
      $("details-tags").append(link);
    }
    if (!dialog.open) {
      previousFocus = document.activeElement;
      dialog.showModal();
      document.body.style.overflow = "hidden";
    }
    if (updateURL) {
      const target = new URL(photo.url, location.origin);
      if (data.lang !== "en") target.searchParams.set("lang", data.lang);
      if (data.sort) target.searchParams.set("sort", data.sort);
      history.replaceState({photo: index}, "", target.pathname + target.search);
    }
    // Preload one bounded neighbour, not the entire album.
    if (photos[index + 1]) {
      const preload = new Image();
      preload.src = photos[index + 1].image + "?size=large";
    }
  }

  function move(delta) {
    const next = index + delta;
    if (next >= 0 && next < photos.length) { show(next); return; }
    const nextPage = data.page + delta;
    if (nextPage >= 1 && nextPage <= data.pages) {
      const target = new URL(cleanBase(), location.origin);
      target.searchParams.set("page", nextPage);
      target.hash = delta > 0 ? "first-photo" : "last-photo";
      location.assign(target.pathname + target.search + target.hash);
    }
  }

  document.querySelectorAll("[data-photo]").forEach((link) => link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    show(Number(link.dataset.photo));
  }));
  $("close-lightbox").addEventListener("click", () => dialog.close());
  $("next-photo").addEventListener("click", () => move(1));
  $("previous-photo").addEventListener("click", () => move(-1));
  dialog.addEventListener("close", () => {
    document.body.style.overflow = "";
    history.replaceState(null, "", cleanBase());
    previousFocus?.focus({preventScroll: true});
  });
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "ArrowRight") { event.preventDefault(); move(1); }
    if (event.key === "ArrowLeft") { event.preventDefault(); move(-1); }
  });
  dialog.addEventListener("touchstart", (event) => { touchStart = event.changedTouches[0]; }, {passive: true});
  dialog.addEventListener("touchend", (event) => {
    if (!touchStart || event.target.closest(".photo-details, button, a")) return;
    const end = event.changedTouches[0];
    if (Math.abs(end.clientX - touchStart.clientX) > 65 && Math.abs(end.clientY - touchStart.clientY) < 70) {
      move(end.clientX < touchStart.clientX ? 1 : -1);
    }
  }, {passive: true});
  $("info-toggle").addEventListener("click", () => {
    const details = $("photo-details");
    details.hidden = !details.hidden;
    $("info-toggle").setAttribute("aria-pressed", String(!details.hidden));
  });
  $("share-photo").addEventListener("click", async () => {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(new URL(photos[index].url, location.origin).href);
        toast("Link copied. Private photographs still need a sharing key.");
      } else {
        toast("Copy this page’s address to share this photograph.");
      }
    } catch { toast("Copy this page’s address to share this photograph."); }
  });
  window.addEventListener("popstate", () => { if (dialog.open) dialog.close(); });
  const initial = photos.findIndex((photo) => photo.filename === data.selected);
  if (initial >= 0) show(initial, false);
  else if (location.hash === "#first-photo") show(0);
  else if (location.hash === "#last-photo") show(photos.length - 1);
}
