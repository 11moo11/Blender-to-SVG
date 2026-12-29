// Draw an SVG in headless Chromium and save it as a PNG.
const fs = require("fs");
const { chromium } = require("playwright");

(async () => {
  const [svg, png] = process.argv.slice(2);
  const text = fs.readFileSync(svg, "utf8").replace(/^<\?xml.*\?>\s*/, "");
  const [, width, height] = text.match(/width="(\d+)" height="(\d+)"/);
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: +width, height: +height } });
  await page.setContent(`<body style="margin:0">${text}</body>`);
  await page.screenshot({ path: png });
  await browser.close();
})();
