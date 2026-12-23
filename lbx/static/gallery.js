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
const gallery = document.querySelector("main[data-view]");
const peerNav = document.querySelector(".collection-nav");

// A tab can remember its place without making a server session or changing a share link.
function remember(key, value) {
  try {
    if (value == null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, JSON.stringify(value));
  } catch { /* Storage is optional. */ }
}

function recall(key) {
  try { return JSON.parse(sessionStorage.getItem(key)); }
  catch { return null; }
}

const photoPrefix = "lbx:photo:";
document.querySelector(".sign-out")?.form.addEventListener("submit", () => {
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith(photoPrefix) || key === "lbx:return") sessionStorage.removeItem(key);
    }
  } catch { /* Storage is optional. */ }
});

const tileSelector = ".cover, [data-photo]";
let selecting = false;
let cursor;
let loadMore;

function focusTile(tile) {
  tile.focus({preventScroll: true});
  tile.scrollIntoView({block: "nearest", behavior: "instant"});
}

// Tab, a click or closing the viewer can also move the cursor.
gallery?.addEventListener("focusin", event => {
  if (selecting && event.target.matches(tileSelector)) cursor = event.target;
});

function setSelectMode(active, returningTo) {
  selecting = active;
  gallery.classList.toggle("selecting", active);
  if (active) {
    cursor = returningTo || gallery.querySelector(tileSelector);
    if (cursor) focusTile(cursor);
  } else {
    cursor?.blur();
    cursor = null;
    if (returningTo) focusTile(returningTo);
  }
}

// Follow the rendered rows, including across sections with different widths.
// Only measure the current and adjacent rows. Home previews hide extra cards.
function cursorTarget(key, step) {
  const tiles = [...gallery.querySelectorAll(tileSelector)];
  const origin = cursor.getBoundingClientRect();
  const horizontal = key === "ArrowLeft" || key === "ArrowRight";
  let next, row;
  let distance = Infinity;
  for (let i = tiles.indexOf(cursor) + step; tiles[i]; i += step) {
    const box = tiles[i].getClientRects()[0];
    if (!box) continue;
    if (horizontal) return {tile: box.top === origin.top ? tiles[i] : null};
    if (box.top === origin.top) continue;
    if (next && box.top !== row) return {tile: next};
    const dx = Math.abs(box.left + box.width / 2 - (origin.left + origin.width / 2));
    if (dx === 0) return {tile: tiles[i]};
    if (dx < distance) {
      next = tiles[i];
      row = box.top;
      distance = dx;
    }
  }
  return {tile: next, atEdge: true};
}

async function moveCursor(key) {
  if (!cursor?.getClientRects().length) return setSelectMode(true);
  const step = key === "ArrowLeft" || key === "ArrowUp" ? -1 : 1;
  let target = cursorTarget(key, step);
  // A batch can end partway through a row. Share any pending viewport
  // request, then measure again unless the user has moved on.
  const pending = target.atEdge && loadMore?.(step);
  if (pending) {
    const start = cursor;
    await pending;
    if (cursor !== start || document.activeElement !== start) return;
    target = cursorTarget(key, step);
  }
  if (target.tile) focusTile(target.tile);
}

let enterPhoto;
function enterGallery() {
  if (selecting) return cursor?.click();
  if (gallery.dataset.album) return location.assign(gallery.dataset.album);
  const album = gallery.querySelector(".album-card");
  if (album && gallery.dataset.view !== "home") return album.click();
  if (enterPhoto) return enterPhoto();
  gallery.querySelector(tileSelector)?.click();
}

const shortcuts = $("shortcuts");
if (shortcuts?.showModal) {
  $("show-shortcuts").hidden = false;
  $("show-shortcuts").addEventListener("click", () => shortcuts.showModal());
}

function plainKey(event) {
  return !event.defaultPrevented && !event.isComposing && !event.altKey && !event.metaKey &&
    !event.ctrlKey && (!event.shiftKey || event.key === "?") && !event.target.isContentEditable;
}

document.addEventListener("keydown", event => {
  if (!gallery || !plainKey(event) || event.target.closest("input, textarea, select")) return;
  if (event.key === "?" && shortcuts?.showModal && !event.repeat) {
    event.preventDefault();
    if (shortcuts.open) shortcuts.close();
    else shortcuts.showModal();
    return;
  }
  if (document.querySelector("dialog[open]")) return;
  const menu = document.querySelector(".main-nav details[open]");
  if (menu) {
    if (event.key === "Escape") {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
    return;
  }
  if (event.key === "/") {
    event.preventDefault();
    $("search")?.focus();
  } else if (event.key === " " && !event.target.closest("button, summary")) {
    event.preventDefault();
    if (!event.repeat) {
      setSelectMode(!selecting);
      remember("lbx:select", selecting);
    }
  } else if (event.key === "Escape" && gallery.dataset.up && !event.repeat) {
    event.preventDefault();
    const up = new URL(gallery.dataset.up, location.origin);
    remember("lbx:return", {to: up.href, path: location.pathname, tag: new URL(location.href).searchParams.get("tag")});
    location.assign(up);
  } else if (event.key === "Enter" && !event.repeat && !event.target.closest("a, button, summary")) {
    event.preventDefault();
    enterGallery();
  } else if (event.key.startsWith("Arrow") && !event.target.closest(".main-nav")) {
    if (selecting) {
      event.preventDefault();
      moveCursor(event.key);
    } else if (peerNav && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
      const rel = event.key === "ArrowLeft" ? "prev" : "next";
      event.preventDefault();
      peerNav.querySelector(`[rel="${rel}"]`)?.click();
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
    const text = fold(input.value.trim());
    const tagsOnly = text.startsWith("#");
    const query = tagsOnly ? text.slice(1).trim() : text;
    if (!query) return;
    // Keep both kinds in reach even if many collections have the same prefix.
    const matches = entries.filter(item => (!tagsOnly || item.kind === "Tag") && item.key.includes(query));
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

const tagViews = document.querySelector(".tag-views");
if (tagViews) {
  // Only an explicit choice changes the preference. Shared links always
  // open in the view selected by the person who copied the URL.
  const url = new URL(location.href);
  const current = tagViews.querySelector('[aria-current="page"]').dataset.view;
  if (url.searchParams.get("view") !== current) {
    url.searchParams.set("view", current);
    history.replaceState(null, "", url);
  }
  tagViews.addEventListener("click", event => {
    const link = event.target.closest("[data-view]");
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const secure = location.protocol === "https:" ? "; Secure" : "";
    document.cookie = "lbx_tag_view=" + link.dataset.view + "; Path=/; Max-Age=31536000; SameSite=Lax" + secure;
  });
}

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

// A page has one scrolling list of covers or photos. The viewport, cursor
// and lightbox share its contiguous range and pending requests at both ends.
function enableScrolling(container, data, galleryURL, label, insert, dialog) {
  const page = Number(data.page);
  const pages = Number(data.pages);
  if (pages === 1) return;
  const pager = document.querySelector(".pagination");
  const observer = "IntersectionObserver" in window ? new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.isIntersecting && !dialog?.open) load(Number(entry.target.dataset.direction));
    }
  }, {rootMargin: "800px 0px"}) : null;

  function boundary(direction, page, label) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "load-more";
    button.dataset.direction = direction;
    button.setAttribute("aria-controls", container.id);
    const edge = {button, page, label};
    button.textContent = label;
    button.addEventListener("click", () => {
      if (edge.stale) location.assign(galleryURL);
      else load(direction);
    });
    container.insertAdjacentElement(direction < 0 ? "beforebegin" : "afterend", button);
    return edge;
  }

  const before = boundary(-1, page - 1, "Earlier " + label);
  const after = boundary(1, page + 1, "More " + label);

  function watch(edge) {
    observer?.unobserve(edge.button);
    edge.button.hidden = edge.page < 1 || edge.page > pages;
    if (!edge.button.hidden && !edge.pending && !edge.failed && !dialog?.open) {
      observer?.observe(edge.button);
    }
  }

  async function fetchBatch(edge, direction) {
    const url = new URL(galleryURL);
    url.searchParams.set("page", edge.page);
    url.searchParams.set("tiles", "1");
    const response = await fetch(url);
    if (!response.ok) throw new Error("Could not load " + label);
    const batch = await response.json();
    if (batch.revision !== Number(data.revision) || batch.total !== Number(data.total) || batch.page !== edge.page) {
      edge.stale = true;
      edge.failed = true;
      edge.button.textContent = "Gallery changed. Reload";
      return;
    }
    const anchor = direction < 0 ? container.querySelector(tileSelector) : null;
    const top = anchor?.getBoundingClientRect().top;
    insert(batch, direction < 0 ? "afterbegin" : "beforeend");
    edge.page += direction;
    if (anchor) {
      // Hold the current tile in place when loading above a deep link.
      edge.button.hidden = edge.page < 1;
      window.scrollBy({top: anchor.getBoundingClientRect().top - top, behavior: "instant"});
    }
  }

  function load(direction) {
    const edge = direction < 0 ? before : after;
    if (edge.stale) {
      if (dialog?.open) toast("Gallery changed. Reload to see the latest items.");
      return;
    }
    if (edge.button.hidden || edge.pending) return edge.pending;
    observer?.unobserve(edge.button);
    edge.button.disabled = true;
    edge.button.textContent = "Loading " + label + "…";
    edge.failed = false;
    edge.pending = fetchBatch(edge, direction).catch(() => {
      edge.failed = true;
      edge.button.textContent = "Couldn’t load " + label + ". Retry";
    }).finally(() => {
      edge.pending = null;
      edge.button.disabled = false;
      if (!edge.failed) edge.button.textContent = edge.label;
      else if (dialog?.open) toast(edge.button.textContent);
      watch(edge);
    });
    return edge.pending;
  }

  function observeEdges() {
    watch(before);
    watch(after);
  }
  pager.hidden = true;
  observeEdges();
  dialog?.addEventListener("close", observeEdges);
  return load;
}

const cards = $("card-list");
// Back may reload the page. Start it at the batch containing the selected
// card instead of fetching every intervening batch to restore the position.
gallery?.addEventListener("click", event => {
  if (!cards && !selecting) return;
  const card = event.target.closest(".cover");
  if (!card || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const url = new URL(location.href);
  if (cards) {
    if (card.dataset.page === "1") url.searchParams.delete("page");
    else url.searchParams.set("page", card.dataset.page);
  }
  history.replaceState({returnCard: card.href}, "", url);
});

if (cards) {
  loadMore = enableScrolling(cards, cards.dataset, location.href, cards.dataset.label, (batch, position) => {
    for (const [kind, html] of Object.entries(batch.blocks)) {
      const shelf = cards.querySelector(`[data-kind="${kind}"]`);
      shelf.insertAdjacentHTML(position, html);
      shelf.closest("section").hidden = false;
    }
  });
}

// Both browser Back and Escape return to the batch containing the active card.
function returnCard() {
  const from = recall("lbx:return");
  if (from) remember("lbx:return", null);
  if (!history.state?.returnCard && from?.to !== location.href) return;
  const card = [...gallery.querySelectorAll(".cover")].find(link => {
    if (from?.to !== location.href) return link.href === history.state.returnCard;
    if (link.pathname !== from.path) return false;
    return !link.classList.contains("tag-card") || new URL(link.href).searchParams.get("tag") === from.tag;
  });
  return card?.getClientRects().length ? card : null;
}

// Enable the cursor as soon as the grid is ready, even if images are still loading.
if (gallery && recall("lbx:select")) setSelectMode(true, returnCard());
window.addEventListener("pageshow", event => {
  if (gallery && (event.persisted || !selecting)) setSelectMode(recall("lbx:select") === true, returnCard());
});

const dataElement = $("photo-data");
if (dataElement && typeof HTMLDialogElement !== "undefined") {
  const data = JSON.parse(dataElement.textContent);
  const photos = [];
  for (const photo of data.photos) photos[photo.number - 1] = photo;
  const dialog = $("lightbox");
  let index = 0;
  let movement = 0;
  let touchStart;
  const image = $("lightbox-image");
  const video = $("lightbox-video");
  const label = $("lightbox-label");

  // Keep the gallery query before show() replaces the URL with a photo link.
  const galleryURL = new URL(data.base, location.origin);
  galleryURL.search = location.search;
  if (data.selected) galleryURL.searchParams.delete("page");
  loadMore = enableScrolling(grid, data, galleryURL, "items", (batch, position) => {
    grid.insertAdjacentHTML(position, batch.html);
    for (const photo of batch.photos) photos[photo.number - 1] = photo;
  }, dialog);

  const positionKey = gallery.dataset.view === "album" ? photoPrefix + data.base : null;
  enterPhoto = () => {
    const saved = positionKey && recall(positionKey);
    if (saved?.revision === data.revision) {
      const photo = photos.find(item => item?.filename === saved.filename);
      if (photo) return show(photo.number - 1);
      // The normal photo URL loads just the batch containing this filename.
      const url = new URL(galleryURL);
      url.pathname = data.base + "/" + encodeURIComponent(saved.filename);
      location.assign(url);
      return;
    }
    show(data.photos[0].number - 1);
  };

  function detail(label, value) {
    if (!value) return;
    const term = document.createElement("dt");
    term.textContent = label;
    const definition = document.createElement("dd");
    definition.textContent = String(value);
    $("details-list").append(term, definition);
  }

  function stopVideo() {
    if (!video.hasAttribute("src")) return;
    video.pause();
    video.removeAttribute("src");
    video.removeAttribute("poster");
    video.load();
    video.hidden = true;
  }

  video.addEventListener("error", () => {
    if (video.hasAttribute("src")) toast("This video couldn’t play. Try downloading the MP4.");
  });
  window.addEventListener("pagehide", () => video.pause());

  function show(next, updateURL = true) {
    index = next;
    const photo = photos[index];
    if (positionKey) remember(positionKey, {revision: data.revision, filename: photo.filename});
    stopVideo();
    image.hidden = Boolean(photo.playback);
    $("viewer-kind").textContent = photo.playback ? "Video viewer" : "Photo viewer";
    if (photo.playback) {
      video.hidden = false;
      video.setAttribute("aria-label", photo.has_title ? photo.title : "Video " + photo.number);
      video.poster = photo.image + "?size=large";
      video.src = photo.playback;
    } else {
      image.classList.add("loading");
      image.alt = photo.has_title ? photo.title : "Photograph " + photo.number;
      image.onload = () => image.classList.remove("loading");
      image.onerror = () => { image.classList.remove("loading"); toast("The photograph couldn’t load. Try opening it again."); };
      image.src = photo.image + "?size=large";
    }
    $("lightbox-title").textContent = photo.has_title && photo.title !== photo.caption ? photo.title : "";
    $("lightbox-caption").textContent = photo.has_caption ? photo.caption : "";
    label.hidden = !photo.has_title && !photo.has_caption;
    label.scrollTop = 0;
    $("lightbox-counter").textContent = String(photo.number).padStart(2, "0") + " / " + String(data.total).padStart(2, "0");
    $("download-photo").href = photo.download;
    $("previous-photo").disabled = index === 0;
    $("next-photo").disabled = index === data.total - 1;
    $("details-name").textContent = photo.filename;
    $("details-list").replaceChildren();
    const meta = photo.metadata;
    if (photo.has_title) detail(photo.playback ? "Video" : "Photograph", photo.title);
    detail("Duration", photo.duration);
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
      const target = new URL("/_/search", location.origin);
      target.searchParams.set("tag", tag);
      if (data.lang !== "en") target.searchParams.set("lang", data.lang);
      link.href = target.href;
      link.textContent = tag;
      $("details-tags").append(link);
    }
    if (!dialog.open) {
      dialog.showModal();
      document.body.style.overflow = "hidden";
    }
    if (photo.playback) dialog.focus({preventScroll: true});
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

  async function move(delta) {
    const next = index + delta;
    if (next < 0 || next >= data.total) return;
    const ticket = ++movement;
    if (!photos[next]) await loadMore(delta);
    if (dialog.open && ticket === movement && photos[next]) show(next);
  }

  grid.addEventListener("click", event => {
    const link = event.target.closest("[data-photo]");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    show(Number(link.dataset.photo));
  });
  $("close-lightbox").addEventListener("click", () => dialog.close());
  $("next-photo").addEventListener("click", () => move(1));
  $("previous-photo").addEventListener("click", () => move(-1));
  dialog.addEventListener("close", () => {
    stopVideo();
    movement++;
    document.body.style.overflow = "";
    history.replaceState(null, "", galleryURL);
    const tile = grid.querySelector(`[data-photo="${index}"]`);
    if (selecting) return focusTile(tile);
    tile.focus({preventScroll: true});
    const bounds = tile.getBoundingClientRect();
    if (bounds.top >= innerHeight || bounds.bottom <= 0) {
      tile.scrollIntoView({block: "center", behavior: "instant"});
    }
  });
  dialog.addEventListener("keydown", (event) => {
    // Give the native controls their own seek and volume keys when focused.
    if (!plainKey(event) || event.target === video) return;
    if (event.key === " " && !video.hidden && !event.target.closest("button, a")) {
      event.preventDefault();
      if (event.repeat) return;
      if (video.paused) video.play().catch(() => {});
      else video.pause();
    }
    if (event.key === "ArrowRight") { event.preventDefault(); move(1); }
    if (event.key === "ArrowLeft") { event.preventDefault(); move(-1); }
  });
  dialog.addEventListener("touchstart", (event) => { touchStart = event.changedTouches[0]; }, {passive: true});
  dialog.addEventListener("touchend", (event) => {
    if (!touchStart || event.target.closest(".photo-details, button, a, video")) return;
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
        toast("Link copied. Private items still need a sharing key.");
      } else {
        toast("Copy this page’s address to share this item.");
      }
    } catch { toast("Copy this page’s address to share this item."); }
  });
  window.addEventListener("popstate", () => { if (dialog.open) dialog.close(); });
  const initial = data.photos.find(photo => photo.filename === data.selected);
  if (initial) show(initial.number - 1, false);
  else if (location.hash === "#first-photo") show(data.photos[0].number - 1);
  else if (location.hash === "#last-photo") show(data.photos.at(-1).number - 1);
}
