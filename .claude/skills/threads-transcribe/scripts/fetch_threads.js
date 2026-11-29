// Open a Threads post (share link or post URL) in headless Chromium,
// print the canonical URL, post text and comments, and save the first video.
// Usage: node fetch_threads.js <url> <out_prefix>
// Writes: <out_prefix>.json (url, author, text, video_url, failed_hosts), <out_prefix>.mp4 if a video exists.
const { chromium } = require('playwright');
const fs = require('fs');
const { spawnSync } = require('child_process');

(async () => {
  const [url, out] = process.argv.slice(2);
  if (!url || !out) { console.error('usage: node fetch_threads.js <url> <out_prefix>'); process.exit(2); }
  const b = await chromium.launch();
  const p = await b.newPage();
  const failed = new Set();
  p.on('requestfailed', r => failed.add(new URL(r.url()).host));
  await p.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 });
  await p.waitForTimeout(8000);
  const body = await p.innerText('body');
  const videos = await p.$$eval('video', v => v.map(x => x.currentSrc || x.src).filter(Boolean));
  const final = p.url().split('?')[0];
  const author = (final.match(/@([^/]+)/) || [])[1] || '';
  const i = body.indexOf('Thread');
  const res = {
    url: final, author,
    restricted: /isn't available to everyone|Thread not available/.test(body),
    text: i >= 0 ? body.slice(i, i + 2500) : body.slice(0, 2500),
    video_url: videos[0] || '',
    failed_hosts: [...failed].filter(h => /cdninstagram|fbcdn/.test(h)),
  };
  await b.close();
  fs.writeFileSync(out + '.json', JSON.stringify(res, null, 2));
  console.log(JSON.stringify({ ...res, text: res.text.slice(0, 600) }, null, 2));
  if (!res.video_url) return;
  // curl honours HTTPS_PROXY (Node's https module does not)
  const r = spawnSync('curl', ['-sSL', '-m', '180', '--fail', '-o', out + '.mp4', res.video_url], { stdio: 'inherit' });
  if (r.status !== 0) { console.error('video download failed (host blocked? add it to allowed hosts)'); process.exit(1); }
  console.log('saved', out + '.mp4');
})();
