/* Run via LBX_BROWSER_TESTS=1 ./dev pytest tests/test_photo_batches.py */
const assert = require("node:assert/strict");
const {chromium} = require(process.env.LBX_PLAYWRIGHT_MODULE || "playwright");

async function checkGrid(browser, mobile) {
  const base = process.argv[2];
  const page = await browser.newPage({
    viewport: mobile ? {width: 390, height: 844} : {width: 1280, height: 800},
    isMobile: mobile, hasTouch: mobile
  });
  page.setDefaultTimeout(4500);
  const errors = [];
  const loads = [];
  const album = base + "/trips/norway";
  const tiles = page.locator("[data-photo]");
  const tile = number => page.locator(`[data-photo="${number - 1}"]`);
  const counter = page.locator("#lightbox-counter");
  const waitForPhoto = number => page.waitForFunction(n =>
    document.querySelector("#lightbox-counter").textContent === String(n).padStart(2, "0") + " / 105", number);
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    const url = new URL(request.url());
    if (url.searchParams.has("tiles")) loads.push(url.searchParams.get("page"));
  });

  const url = album + "?sort=name%3Arev&lang=it";
  await page.goto(url);
  assert.equal(await tiles.count(), 48);
  assert.equal(await page.locator(".pagination").isVisible(), false);
  await page.evaluate(() => { window.originalGrid = document.querySelector("#photo-grid"); });
  await tile(48).scrollIntoViewIfNeeded();
  await tile(96).waitFor({state: "attached"});
  assert.equal(await tile(49).locator(".photo-text").textContent(), "Foto 57");
  await tile(48).click();
  await waitForPhoto(48);
  await page.keyboard.press("ArrowRight");
  await waitForPhoto(49);
  assert.match(page.url(), /image-057.jpg/);
  const pendingDownload = page.waitForEvent("download");
  await page.locator("#download-photo").click();
  const download = await pendingDownload;
  assert.equal(download.suggestedFilename(), "image-057.jpg");
  assert.equal(await download.failure(), null);
  await page.keyboard.press("Escape");
  await page.waitForURL(url);
  assert.ok(await tile(49).evaluate(el => el === document.activeElement));
  await tile(96).scrollIntoViewIfNeeded();
  await tile(105).waitFor({state: "attached"});
  assert.equal(await tiles.count(), 105);
  assert.equal(await page.locator(".load-more:visible").count(), 0);
  assert.deepEqual(loads, ["2", "3"]);
  assert.ok(await page.evaluate(() => window.originalGrid === document.querySelector("#photo-grid")));
  await tile(105).click();
  assert.equal(await counter.textContent(), "105 / 105");
  assert.ok(await page.locator("#next-photo").isDisabled());

  // Enter directly on the first photo of the second batch, then cross backwards.
  await page.goto(album + "/image-049.jpg?sort=name");
  await waitForPhoto(49);
  await page.keyboard.press("ArrowLeft");
  await waitForPhoto(48);
  assert.match(page.url(), /image-048.jpg/);
  await page.keyboard.press("Escape");
  await page.waitForURL(album + "?sort=name");
  await page.waitForFunction(() => {
    const rect = document.querySelector('[data-photo="47"]').getBoundingClientRect();
    return rect.bottom > 0 && rect.top < innerHeight;
  });

  // A failed fetch leaves a working retry and retains the original search.
  const results = base + "/_/search?tag=summer&lang=it&view=photos";
  await page.goto(results);
  await page.route("**/*tiles=1", route => route.abort(), {times: 1});
  await tile(48).scrollIntoViewIfNeeded();
  await page.getByRole("button", {name: /Retry/}).click();
  await tile(49).click();
  await waitForPhoto(49);
  assert.equal(await page.locator("#lightbox-caption").textContent(), "Foto 49");
  await page.keyboard.press("Escape");
  await page.waitForURL(results);
  assert.equal(await tiles.count(), 96);

  // Don't mix a new library revision into a grid that's already on screen.
  await page.route("**/*tiles=1", async route => {
    const response = await route.fetch();
    const batch = await response.json();
    await route.fulfill({response, json: {...batch, revision: batch.revision + 1}});
  }, {times: 1});
  await tile(96).scrollIntoViewIfNeeded();
  const reload = page.getByRole("button", {name: /Gallery changed/});
  await reload.waitFor();
  assert.equal(await tiles.count(), 96);
  const requests = loads.length;
  await Promise.all([page.waitForEvent("load"), reload.click()]);
  assert.equal(page.url(), results);
  assert.equal(loads.length, requests);
  assert.equal(await tiles.count(), 48);

  // The first collection batch contains only folders. Reveal the album
  // section once and keep adding cards to its grid in path order.
  const covers = page.locator("#card-list .cover");
  async function scrollCards(url, total) {
    loads.length = 0;
    await page.goto(url);
    assert.equal(await page.locator(".pagination").isVisible(), false);
    for (let n = 24; n < total; n += 24) {
      await covers.nth(n - 1).scrollIntoViewIfNeeded();
      await covers.nth(n).waitFor({state: "attached"});
    }
    assert.equal(page.url(), url);
    assert.equal(await covers.count(), total);
    assert.equal(new Set(await covers.evaluateAll(items => items.map(a => a.href))).size, total);
    assert.equal(await page.locator(".load-more:visible").count(), 0);
  }
  await scrollCards(base + "/trips?lang=it", 77);
  assert.deepEqual(loads, ["2", "3", "4"]);
  assert.equal(await page.locator("#albums-title:visible").count(), 1);
  assert.equal(await covers.nth(24).getAttribute("href"), "/trips/side-24?lang=it");
  assert.equal(await covers.nth(25).getAttribute("href"), "/trips/norway?lang=it");

  const bike = base + "/_/search?tag=bike&view=albums&lang=it";
  await scrollCards(bike, 51);
  assert.deepEqual(loads, ["2", "3"]);
  assert.equal(await covers.last().locator(".cover-title").textContent(), "Giro 50");
  await covers.last().click();
  await page.waitForURL(base + "/trips/ride-50?tag=bike&lang=it");
  assert.equal(await tiles.count(), 2);
  await page.goBack();
  await page.waitForFunction(() => {
    const rect = document.querySelector('a.cover[href="/trips/ride-50?tag=bike&lang=it"]')?.getBoundingClientRect();
    return rect && rect.bottom > 0 && rect.top < innerHeight;
  });
  await page.goto(bike + "&page=2");
  await page.locator('a.cover[href="/trips/ride-00?tag=bike&lang=it"]').waitFor({state: "attached"});
  assert.equal(await covers.first().locator(".cover-title").textContent(), "Giro 0");
  assert.deepEqual(errors, []);
  await page.close();
}

function keyboardControls(page) {
  page.setDefaultTimeout(3500);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const key = name => page.keyboard.press(name);
  const navigate = async (name, path) => {
    await key(name);
    await page.waitForURL(process.argv[2] + path);
  };
  const focused = selector => page.waitForFunction(s => document.activeElement.matches(s), selector);
  return {key, navigate, focused, errors};
}

async function checkKeyboard(browser) {
  const base = process.argv[2];
  const page = await browser.newPage();
  const {key, navigate, focused, errors} = keyboardControls(page);
  const viewer = page.locator("#lightbox");

  async function shortcuts() {
    const help = page.getByRole("dialog", {name: "Keyboard shortcuts"});
    await key("?");
    await help.waitFor();
    await key("ArrowRight");
    await key("Escape");
    await help.waitFor({state: "hidden"});
  }

  // The first 24 cards are subfolders. Enter still opens the first album.
  await page.goto(base + "/trips?lang=it");
  await shortcuts();
  await navigate("Enter", "/trips/norway?lang=it");
  await key("ArrowLeft");
  assert.equal(page.url(), base + "/trips/norway?lang=it");
  await navigate("ArrowRight", "/trips/ride-00?lang=it");
  await key("Enter");
  await viewer.waitFor();
  await shortcuts();
  assert.ok(await viewer.isVisible());
  assert.equal(await page.locator("#lightbox-counter").innerText(), "01 / 02");
  await key("ArrowRight");
  await key("ArrowRight");
  assert.equal(await page.locator("#lightbox-counter").innerText(), "02 / 02");
  await navigate("Escape", "/trips/ride-00?lang=it");
  await navigate("ArrowRight", "/trips/ride-01?lang=it");
  await navigate("ArrowLeft", "/trips/ride-00?lang=it");
  await key("Enter");
  await viewer.waitFor();
  assert.equal(await page.locator("#lightbox-counter").innerText(), "02 / 02");
  await navigate("Escape", "/trips/ride-00?lang=it");
  await navigate("Escape", "/trips?page=2&lang=it");
  await focused('a.album-card[href="/trips/ride-00?lang=it"]');
  await navigate("Escape", "/?lang=it");
  await focused('a.folder-card[href="/trips?lang=it"]');

  // Remember a photo outside the first batch across a real page navigation.
  await page.goto(base + "/trips/norway/image-100.jpg?sort=name");
  await viewer.waitFor();
  await navigate("Escape", "/trips/norway?sort=name");
  await navigate("ArrowRight", "/trips/ride-00");
  await navigate("ArrowLeft", "/trips/norway");
  await key("Enter");
  await viewer.waitFor();
  assert.match(page.url(), /image-100.jpg/);

  await page.goto(base + "/trips/ride-00");
  await key("/");
  await page.keyboard.type("bike?");
  await key("ArrowLeft");
  assert.equal(await page.locator("#search").inputValue(), "bike?");
  assert.equal(await page.locator("#shortcuts").isVisible(), false);
  await key("Escape");
  assert.equal(page.url(), base + "/trips/ride-00");

  // Follow the tag across a batch boundary, then return to its active card.
  await page.goto(base + "/_/search?tag=bike&view=albums");
  await navigate("ArrowRight", "/_/search?tag=summer&view=albums");
  await navigate("ArrowLeft", "/_/search?tag=bike&view=albums");
  await navigate("Enter", "/trips/ride-00?tag=bike");
  await key("ArrowLeft");
  assert.equal(page.url(), base + "/trips/ride-00?tag=bike");
  await page.goto(base + "/trips/ride-23?tag=bike");
  await navigate("ArrowRight", "/trips/ride-24?tag=bike");
  await navigate("Escape", "/_/search?tag=bike&view=albums&page=2");
  await focused('a.album-card[href="/trips/ride-24?tag=bike"]');
  await navigate("Enter", "/trips/ride-24?tag=bike");
  assert.deepEqual(errors, []);
  await page.close();
}

async function checkSelectMode(browser) {
  const base = process.argv[2];
  const page = await browser.newPage({viewport: {width: 1280, height: 800}});
  const {key, navigate, focused, errors} = keyboardControls(page);

  // The home page has separate rows for collections, tags and recent albums.
  await page.goto(base + "/");
  await key("Space");
  await focused('.folder-card[href="/trips"]');
  await key("ArrowDown");
  await focused('.tag-card[href*="tag=bike"]');
  await navigate("Enter", "/_/search?tag=bike&view=albums");
  await focused('.album-card[href="/trips/ride-00?tag=bike"]');
  await key("ArrowRight");
  await key("ArrowDown");
  await focused('.album-card[href="/trips/ride-06?tag=bike"]');
  await key("ArrowUp");
  await navigate("Enter", "/trips/ride-01?tag=bike");

  // No arrow may leave the album, even at an edge or on a short row.
  await focused('[data-photo="0"]');
  await key("ArrowLeft");
  await key("ArrowRight");
  await key("ArrowRight");
  await key("ArrowDown");
  await focused('[data-photo="1"]');
  await key("Enter");
  await page.locator("#lightbox[open]").waitFor();
  assert.equal(await page.locator("#lightbox-counter").innerText(), "02 / 02");
  await key("ArrowLeft");
  await navigate("Escape", "/trips/ride-01?tag=bike");
  await focused('[data-photo="0"]');
  await navigate("Escape", "/_/search?tag=bike&view=albums");
  await focused('.album-card[href="/trips/ride-01?tag=bike"]');
  await key("ArrowRight");
  await navigate("Enter", "/trips/ride-02?tag=bike");
  await focused('[data-photo="0"]');

  // Search and the shortcuts dialog keep their own keyboard controls.
  await key("?");
  await key("Escape");
  await key("/");
  await page.keyboard.type("a b");
  assert.equal(await page.locator("#search").inputValue(), "a b");
  await page.locator("#search").blur();
  await key("ArrowRight");
  await focused('[data-photo="1"]');
  await key("Space");
  await navigate("ArrowRight", "/trips/ride-03?tag=bike");
  await navigate("ArrowLeft", "/trips/ride-02?tag=bike");

  // Toggling select mode on an already focused tile must restore its cursor.
  await key("Enter");
  await page.locator("#lightbox[open]").waitFor();
  await navigate("Escape", "/trips/ride-02?tag=bike");
  await focused('[data-photo="0"]');
  await key("Space");
  await key("ArrowRight");
  await focused('[data-photo="1"]');
  await navigate("Escape", "/_/search?tag=bike&view=albums");
  await navigate("Escape", "/");
  await focused('.tag-card[href*="tag=bike"]');
  await key("ArrowRight");
  await navigate("Enter", "/_/search?tag=summer&view=albums");
  await page.goBack();
  await focused('.tag-card[href*="tag=summer"]');
  assert.deepEqual(errors, []);
  await page.close();
}

async function checkCursorBatches(browser) {
  const base = process.argv[2];
  const page = await browser.newPage({viewport: {width: 1280, height: 800}});
  const {key, navigate, focused, errors} = keyboardControls(page);
  // Make the arrow key request each batch, without viewport preloading.
  await page.addInitScript(() => { delete window.IntersectionObserver; });
  await page.goto(base + "/trips");
  await key("Space");
  await navigate("Enter", "/trips/side-00");
  await focused('.album-card[href="/trips/side-00/stop"]');
  await navigate("Escape", "/trips");
  await focused('.folder-card[href="/trips/side-00"]');

  // Five columns, 24 cards per batch. The fifth card in row five arrives
  // with the first albums. Keep the same column when changing sections.
  for (let i = 0; i < 5; i++) await key("ArrowRight");
  await focused('.folder-card[href="/trips/side-04"]');
  for (let i = 0; i < 4; i++) await key("ArrowDown");
  await focused('.folder-card[href="/trips/side-24"]');
  await key("ArrowDown");
  await navigate("Enter", "/trips/ride-03");
  await navigate("Escape", "/trips?page=2");
  await focused('.album-card[href="/trips/ride-03"]');

  // After going up, the previous batch is above the first visible card.
  await key("ArrowUp");
  await focused('.folder-card[href="/trips/side-24"]');
  await key("ArrowUp");
  await focused('.folder-card[href="/trips/side-19"]');

  await page.goto(base + "/trips/norway?sort=name");
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForFunction(() => getComputedStyle(document.querySelector("#photo-grid"))
    .gridTemplateColumns.split(" ").length === 2);
  await key("ArrowRight");
  for (let i = 0; i < 24; i++) await key("ArrowDown");
  await focused('[data-photo="49"]');
  await key("Enter");
  await page.locator("#lightbox[open]").waitFor();
  assert.match(page.url(), /image-050.jpg/);
  assert.deepEqual(errors, []);
  await page.close();
}

async function checkPagination(browser) {
  const page = await browser.newPage({javaScriptEnabled: false});
  page.setDefaultTimeout(4500);
  await page.goto(process.argv[2] + "/trips/norway?sort=name%3Arev&lang=it");
  await page.locator(".pagination a", {hasText: "Next"}).click();
  assert.equal(await page.locator(".photo-text").first().textContent(), "Foto 57");
  await page.locator(".pagination a", {hasText: "Previous"}).click();
  assert.equal(await page.locator(".photo-text").first().textContent(), "Foto 105");
  await page.goto(process.argv[2] + "/_/search?tag=bike&view=albums&lang=it");
  await page.locator(".pagination a", {hasText: "Next"}).click();
  assert.equal(await page.locator(".album-card .cover-title").first().textContent(), "Giro 24");
  await page.close();
}

(async () => {
  const browser = await chromium.launch({headless: true,
    ...(process.env.LBX_BROWSER_PATH ? {executablePath: process.env.LBX_BROWSER_PATH} : {}),
    args: ["--no-sandbox"]});
  try {
    await checkGrid(browser, false);
    await checkGrid(browser, true);
    await checkPagination(browser);
    await checkKeyboard(browser);
    await checkSelectMode(browser);
    await checkCursorBatches(browser);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
