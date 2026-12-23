/* Run via LBX_BROWSER_TESTS=1 ./dev pytest tests/test_video_sync.py */
const assert = require("node:assert/strict");
const {chromium} = require(process.env.LBX_PLAYWRIGHT_MODULE || "playwright");

async function check(browser, mobile) {
  const page = await browser.newPage({
    viewport: mobile ? {width: 390, height: 844} : {width: 1280, height: 800},
    isMobile: mobile, hasTouch: mobile
  });
  page.setDefaultTimeout(6000);
  const failures = [];
  const streams = [];
  page.on("pageerror", error => failures.push(error.message));
  page.on("request", request => {
    if (request.url().includes("/_/video/")) streams.push(request.url());
  });
  const base = process.argv[2] + "/trips/norway";
  await page.goto(base + "?sort=name");
  const movie = page.locator("#lightbox-video");
  const image = page.locator("#lightbox-image");
  await page.locator(".video-badge").click();
  await movie.waitFor();
  assert.equal(await image.isVisible(), false);
  assert.equal(streams.length, 0);
  assert.equal(await page.locator("#download-photo").getAttribute("href"), "/_/video/trips/norway/sea.mov?download=1");
  assert.equal(await movie.evaluate(el => el.paused && el.controls && el.playsInline), true);
  assert.match(page.url(), /sea.mov/);
  if (await movie.evaluate(el => el.canPlayType('video/mp4; codecs="avc1.42E01E"'))) {
    await page.keyboard.press("Space");
    await page.waitForFunction(() => document.querySelector("video").currentTime > 0);
    await movie.evaluate(el => { el.currentTime = 2; });
    await page.waitForFunction(() => document.querySelector("video").currentTime >= 2);
    assert.ok(streams.length > 0);
    console.log("H.264 playback and seek passed");
  } else {
    console.log("Browser lacks H.264. Testing poster, navigation and download only.");
  }
  await page.keyboard.press("ArrowLeft");
  await image.waitFor();
  assert.ok(await movie.evaluate(el => el.paused && !el.hasAttribute("src")));
  await page.keyboard.press("ArrowRight");
  await movie.waitFor();
  await page.keyboard.press("Escape");
  await page.waitForURL(base + "?sort=name");
  assert.ok(await movie.evaluate(el => el.paused && !el.hasAttribute("src")));
  await page.goto(base + "/sea.mov");
  await movie.waitFor();
  const download = page.waitForEvent("download");
  await page.locator("#download-photo").click();
  assert.equal((await download).suggestedFilename(), "sea.mp4");
  assert.equal(await (await download).failure(), null);
  assert.deepEqual(failures, []);
  await page.close();
}

(async () => {
  const browser = await chromium.launch({headless: true,
    ...(process.env.LBX_BROWSER_PATH ? {executablePath: process.env.LBX_BROWSER_PATH} : {}),
    args: ["--no-sandbox"]});
  try {
    await check(browser, false);
    await check(browser, true);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
