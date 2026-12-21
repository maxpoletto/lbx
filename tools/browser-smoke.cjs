/* Optional browser check. Install Playwright separately; no Node build is needed. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require(process.env.LBX_PLAYWRIGHT_MODULE || "playwright");

async function checkReturnToResults(page) {
  const results = page.url();
  await page.locator("[data-photo]").first().click();
  assert.equal(await page.locator("#lightbox").isVisible(), true);
  await page.keyboard.press("Escape");
  await page.waitForURL(results, {timeout: 2500});
}

async function checkCovers(page) {
  const tiles = await page.locator(".cover:visible").evaluateAll(items => items.map(item => {
    const {width, height} = item.getBoundingClientRect();
    return {width, height};
  }));
  assert.ok(tiles.length);
  for (const {width, height} of tiles) {
    assert.ok(width > 0 && width <= 540);
    assert.ok(Math.abs(width - height * 1.6) < 1, `Expected a 16:10 cover, got ${width} × ${height}`);
  }
}

async function checkBanner(page) {
  const banner = page.locator(".album-banner");
  await banner.waitFor();
  assert.ok(await banner.evaluate(el => {
    const bounds = el.getBoundingClientRect();
    return bounds.width === document.documentElement.clientWidth &&
      bounds.height === 500 && getComputedStyle(el).objectFit === "cover";
  }));
}

async function checkPhotoOrder(page, columns) {
  assert.equal(await page.locator("#photo-grid").evaluate(grid =>
    getComputedStyle(grid).gridTemplateColumns.split(" ").length), columns);
  const positions = await page.locator("[data-photo]").evaluateAll(tiles =>
    tiles.map(tile => {
      const {x, y, width} = tile.getBoundingClientRect();
      return {x, y, width};
    }));
  assert.ok(positions.length >= 3);
  assert.ok(positions.every(tile => tile.width > 0 && tile.width <= 320));
  positions.slice(1).forEach(({x, y}, i) => {
    if ((i + 1) % columns) {
      assert.equal(y, positions[i].y);
      assert.ok(x > positions[i].x);
    } else {
      assert.equal(x, positions[0].x);
      assert.ok(y > positions[i].y);
    }
  });
}

(async () => {
  const base = process.env.LBX_BASE_URL || "http://127.0.0.1:8001";
  const browser = await chromium.launch({headless: true,
    ...(process.env.LBX_BROWSER_PATH ? {executablePath: process.env.LBX_BROWSER_PATH} : {}),
    args: ["--no-sandbox"]});
  const errors = [];
  const external = [];
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1100}});
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", request => {
      if (!request.url().startsWith(base) && !request.url().startsWith("data:")) external.push(request.url());
    });
    await page.goto(base);
    await page.waitForLoadState("networkidle");
    assert.match(await page.title(), /Photo library/);
    await page.locator(".folder-card img").first().waitFor();
    await page.screenshot({path: "/tmp/lbx-desktop.png", fullPage: true});
    await checkCovers(page);
    await page.setViewportSize({width: 1024, height: 768});
    await checkCovers(page);
    const albums = page.locator(".album-card");
    assert.equal((await albums.first().boundingBox()).width, (await albums.last().boundingBox()).width);
    await page.setViewportSize({width: 1440, height: 1100});
    await page.locator("#collections-menu summary").click();
    assert.ok(await page.locator("#collections-menu .dropdown").isVisible());
    await page.locator("#tags-menu summary").click();
    assert.ok(await page.locator("#tags-menu .dropdown").isVisible());
    assert.ok(await page.locator("#collections-menu .dropdown").isHidden());
    await page.keyboard.press("Escape");
    assert.ok(await page.locator("#tags-menu .dropdown").isHidden());
    await page.keyboard.press("/");
    const search = page.getByRole("combobox", {name: "Search photographs"});
    assert.equal(await search.evaluate(el => document.activeElement === el), true);
    await search.fill("family");
    assert.equal(await page.getByRole("option").count(), 0);
    await search.fill("TRAV");
    assert.equal(await page.getByRole("option").count(), 2);
    await search.press("ArrowUp");
    assert.match(await page.locator('[role=option][aria-selected=true]').innerText(), /Tag/);
    await search.press("Escape");
    assert.equal(await search.inputValue(), "TRAV");
    assert.equal(await search.getAttribute("aria-expanded"), "false");
    await search.press("ArrowDown");
    await search.press("Enter");
    await page.waitForURL(base + "/journeys");
    await checkCovers(page);
    const pair = page.locator(".album-card");
    assert.equal(await pair.count(), 2);
    assert.equal((await pair.first().boundingBox()).width, 540);
    assert.equal((await pair.last().boundingBox()).x - (await pair.first().boundingBox()).x, 546);
    await page.keyboard.press("ArrowLeft");
    await page.waitForURL(base + "/closer-to-home");
    await page.keyboard.press("ArrowRight");
    await page.waitForURL(base + "/journeys");
    await page.keyboard.press("ArrowRight");
    await page.waitForURL(base + "/wild-places");
    await checkCovers(page);
    assert.equal((await page.locator(".album-card").boundingBox()).width, 540);
    await search.fill("water");
    await search.press("ArrowLeft");
    assert.equal(await search.evaluate(el => el.selectionStart), 4);
    assert.equal(page.url(), base + "/wild-places");
    await page.getByRole("option", {name: /water/i}).click();
    await page.waitForURL(/search\?tag=water&view=albums/);
    const tagViews = page.getByRole("navigation", {name: "Tag results"});
    assert.equal(await tagViews.locator('[aria-current="page"]').getAttribute("data-view"), "albums");
    assert.equal(await page.locator(".album-card").count(), 2);
    await page.locator(".album-card").filter({hasText: "Lakes"}).click();
    await page.waitForURL(base + "/closer-to-home/quiet-mornings");
    assert.equal(await page.locator("[data-photo]").count(), 3);
    await page.goBack();
    await tagViews.getByRole("link", {name: "Photographs 6"}).click();
    await page.waitForURL(/search\?tag=water&view=photos/);
    await checkReturnToResults(page);
    await search.fill("#travel");
    assert.equal(await page.getByRole("option").count(), 1);
    await search.press("Enter");
    await page.waitForURL(/q=%23travel&view=photos/);
    assert.equal(await page.locator("[data-photo]").count(), 6);
    await page.goto(base + "/_/search?tag=water&view=albums");
    assert.equal(await page.locator(".album-card").count(), 2);
    await page.goto(base + "/_/search?tag=coast");
    await page.waitForURL(/tag=coast&view=photos/);
    await tagViews.getByRole("link", {name: "Albums 1"}).click();
    await page.waitForURL(/tag=coast&view=albums/);
    await page.locator(".brand").click();
    await page.locator(".album-card").filter({hasText: "Mountains and rivers"}).click();
    await checkBanner(page);
    await checkPhotoOrder(page, 5);
    const firstTile = page.locator("[data-photo]").first();
    const normalWidth = (await firstTile.boundingBox()).width;
    await page.locator("#density-toggle").click();
    assert.ok((await firstTile.boundingBox()).width < normalWidth);
    await page.locator("#density-toggle").click();
    const firstCaption = await page.locator(".photo-text").first().textContent();
    const albumURL = page.url();
    await page.locator("[data-photo]").first().click();
    assert.equal(await page.locator("#lightbox").evaluate(element => element.open), true);
    assert.equal(await page.locator("#lightbox-caption").textContent(), firstCaption);
    assert.equal(await page.locator("#lightbox-caption").evaluate(el => getComputedStyle(el).fontSize), "16px");
    assert.equal(await page.locator("#lightbox-counter").innerText(), "01 / 03");
    await page.waitForFunction(() => document.querySelector("#lightbox-image").complete && document.querySelector("#lightbox-image").naturalWidth > 0 && !document.querySelector("#lightbox-image").classList.contains("loading"));
    const title = await page.locator("#lightbox-title").innerText();
    await page.keyboard.press("ArrowRight");
    await page.waitForFunction(() => document.querySelector("#lightbox-image").complete && !document.querySelector("#lightbox-image").classList.contains("loading"));
    assert.notEqual(await page.locator("#lightbox-title").innerText(), title);
    await page.getByRole("button", {name: "Show photograph details"}).click();
    assert.equal(await page.locator("#photo-details").isVisible(), true);
    assert.equal(await page.locator("#details-name").innerText(), "02-mountain-ridge.jpg");
    assert.match(await page.locator("#details-list").innerText(), /1400 × 1000/);
    await page.screenshot({path: "/tmp/lbx-lightbox.png"});
    await page.keyboard.press("Escape");
    await page.waitForURL(albumURL);
    assert.equal(await page.locator("#lightbox").evaluate(element => element.open), false);
    await page.selectOption("#sort", "name:rev");
    await page.waitForURL(/sort=name%3Arev/);
    await page.keyboard.press("/");
    await search.fill("mountain");
    await search.press("Enter");
    await page.waitForURL(/search\?q=mountain/);
    await checkReturnToResults(page);
    const locked = await page.goto(base + "/keepsakes");
    assert.equal(locked.status(), 403);
    assert.equal(await page.getByRole("heading", {name: "Sharing key required"}).count(), 1);
    const directory = process.env.LBX_DEMO_DIR || ".demo";
    const manifest = path.join(directory, "library", "manifest.json");
    const {site_id: siteId} = JSON.parse(fs.readFileSync(manifest, "utf8"));
    assert.match(siteId, /^[0-9a-f]{32}$/);
    const home = process.env.XDG_CONFIG_HOME || path.join(require("node:os").homedir(), ".config");
    const profile = path.join(home, "lbx", "libraries", siteId, "config.json");
    const credentials = JSON.parse(fs.readFileSync(profile, "utf8"));
    await page.goto(base + "/keepsakes?key=" + encodeURIComponent(credentials.access.family.token));
    assert.equal(new URL(page.url()).searchParams.has("key"), false);
    await page.locator(".album-card").click();
    await page.locator("[data-photo]").click();
    await page.waitForFunction(() => document.querySelector("#lightbox-image").naturalWidth > 0);
    await page.keyboard.press("Escape");
    await page.getByRole("button", {name: "Forget sharing keys"}).click();
    await page.waitForURL(base + "/");

    const mobile = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
    mobile.on("pageerror", error => errors.push(error.message));
    await mobile.goto(base);
    await mobile.waitForLoadState("networkidle");
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await mobile.screenshot({path: "/tmp/lbx-home-mobile.png", fullPage: true});
    await checkCovers(mobile);
    await mobile.locator("#search").fill("mount");
    await mobile.getByRole("option", {name: /mountains/i}).tap();
    await mobile.waitForURL(/search\?tag=mountains&view=albums/);
    await checkCovers(mobile);
    await mobile.waitForFunction(() => [...document.querySelectorAll(".album-card img")].every(img => img.naturalWidth));
    await mobile.screenshot({path: "/tmp/lbx-tag-mobile.png"});
    await mobile.locator('.tag-views [data-view="photos"]').tap();
    await mobile.waitForURL(/tag=mountains&view=photos/);
    assert.equal(await mobile.locator("[data-photo]").count(), 6);
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await mobile.locator(".brand").tap();
    await mobile.waitForURL(base + "/");
    assert.equal(await mobile.locator(".album-card:visible").count(), 4);
    await mobile.getByRole("link", {name: "More recent albums"}).tap();
    await mobile.waitForURL(/section=albums/);
    assert.equal(await mobile.locator(".album-card:visible").count(), 5);
    await checkCovers(mobile);
    await mobile.locator("#collections-menu summary").tap();
    await mobile.locator("#collections-menu a").filter({hasText: "Travel"}).tap();
    await mobile.locator(".album-card").filter({hasText: "Mountains and rivers"}).click();
    await checkBanner(mobile);
    await mobile.waitForLoadState("networkidle");
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await mobile.waitForFunction(() => [...document.querySelectorAll(".photo-tile img")].every(image => image.complete && image.naturalWidth > 0));
    await checkPhotoOrder(mobile, 2);
    await mobile.locator("#density-toggle").click();
    await checkPhotoOrder(mobile, 3);
    const label = mobile.locator(".photo-text").first();
    assert.ok(await label.evaluate(el => el.scrollWidth > el.clientWidth && getComputedStyle(el).textOverflow === "ellipsis"));
    assert.ok(await mobile.locator(".photo-index").first().isVisible());
    await mobile.locator("#density-toggle").click();
    await mobile.screenshot({path: "/tmp/lbx-mobile.png", fullPage: true});
    await mobile.locator("[data-photo]").first().click();
    await mobile.waitForFunction(() => document.querySelector("#lightbox-image").naturalWidth > 0);
    assert.equal(await mobile.locator("#lightbox-caption").evaluate(el => getComputedStyle(el).fontSize), "16px");
    await mobile.getByRole("button", {name: "Next photograph"}).click();
    await mobile.getByRole("button", {name: "Close photograph"}).click();
    assert.equal(await mobile.locator("#lightbox").evaluate(element => element.open), false);
    assert.deepEqual(errors, []);
    assert.deepEqual(external, []);
    console.log("Desktop/mobile navigation, lightbox, search, sort, private sharing, logout, and local-only assets passed.");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
