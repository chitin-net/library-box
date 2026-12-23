/* DOM tests for the media UI (Task D), including the captive-portal (CNA)
 * escape hatch — the failure mode that silently ruins a live demonstration.
 * Run: node tests/portal_media_dom_test.mjs   (pytest wraps this)
 */
import { LB, walk, classesOf, byClass, allText, sandbox } from "./portal_dom_shim.mjs";

let failures = 0, passes = 0;
function check(name, cond, detail) {
  if (cond) { passes++; console.log("  ok   " + name); }
  else { failures++; console.log("  FAIL " + name + (detail ? " — " + detail : "")); }
}

const nav = sandbox.navigator;

function withUA(ua, fn) {
  const prev = nav.userAgent;
  nav.userAgent = ua;
  try { return fn(); } finally { nav.userAgent = prev; }
}

console.log("portal media DOM tests");

// --- CNA detection ---------------------------------------------------------
{
  check("isCaptiveBrowser is exported for testing", typeof LB.isCaptiveBrowser === "function");

  const IOS_CNA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) " +
                  "AppleWebKit/605.1.15 CaptiveNetworkSupport-444.40.2 wispr";
  const ANDROID_CNA = "Mozilla/5.0 (Linux; Android 12; Pixel 5; wv) " +
                      "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/120 Mobile Safari/537.36";
  const IOS_SAFARI = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) " +
                     "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1";
  const ANDROID_CHROME = "Mozilla/5.0 (Linux; Android 12; Pixel 5) AppleWebKit/537.36 " +
                         "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36";

  check("iOS captive mini-browser detected", withUA(IOS_CNA, () => LB.isCaptiveBrowser()));
  check("Android WebView captive detected", withUA(ANDROID_CNA, () => LB.isCaptiveBrowser()));
  check("full mobile Safari is NOT flagged", withUA(IOS_SAFARI, () => LB.isCaptiveBrowser()) === false,
        "a false positive nags every normal user");
  check("full Android Chrome is NOT flagged", withUA(ANDROID_CHROME, () => LB.isCaptiveBrowser()) === false);
}

// --- CNA banner ------------------------------------------------------------
{
  const banner = LB.cnaBanner();
  const text = allText(banner);
  check("banner names the box address so it can be retyped",
        text.includes(sandbox.location.host), text.slice(0, 160));
  check("banner tells the user to open a normal browser",
        /browser/i.test(text), text.slice(0, 160));
  check("banner explains why (sign-in window is a poor media host)",
        /sign-in|sign in|log-?in window|mini-browser|this window/i.test(text),
        text.slice(0, 200));
  check("banner is a real element, not raw markup",
        banner && banner.tagName && walk(banner).every(n => n.tagName !== "SCRIPT"));
}

// --- media item rendering --------------------------------------------------
{
  const clean = {
    rel_path: "audio/music/a.mp3", kind: "audio", tier: "direct_play",
    title: "A song", artist: "Someone", album: "An album", duration_s: 187,
    size_bytes: 100, thumb: "thumbs/a.jpg", caveats: [], subtitles: [],
    download: true, src: "/media/audio/music/a.mp3",
  };
  const caveated = { ...clean, rel_path: "audio/music/o.opus", title: "Odd",
                     tier: "caveats", thumb: "",
                     caveats: ["Opus audio: fine on Android and current Safari"],
                     src: "/media/audio/music/o.opus" };

  const n = LB.mediaItemNode(clean);
  const t = allText(n);
  check("item shows its title and duration", t.includes("A song") && /3:07/.test(t), t);
  check("clean item carries no caveat flag", byClass(n, "media-caveat").length === 0);

  const links = walk(n).filter(x => x.tagName === "A");
  const dl = links.filter(a => a.getAttribute("download") !== undefined
                            || /download/i.test(a.textContent));
  check("download is offered as a peer control", dl.length >= 1,
        "links=" + links.map(a => a.textContent).join("|"));
  check("download points at the media path",
        dl.length >= 1 && String(dl[0].getAttribute("href")).startsWith("/media/"));

  const imgs = walk(n).filter(x => x.tagName === "IMG");
  check("cover art rendered from the on-box thumb cache",
        imgs.length === 1 && imgs[0].getAttribute("src") === "/api/media/thumb/thumbs/a.jpg");

  const c = LB.mediaItemNode(caveated);
  const flag = byClass(c, "media-caveat");
  check("caveated item is visibly flagged", flag.length === 1);
  check("caveat flag is glyph + TEXT, never colour alone",
        flag.length === 1 && /may not play/i.test(flag[0].textContent)
        && /Opus/.test(flag[0].textContent), flag.length ? flag[0].textContent : "");
  check("no cover art element when there is no thumb",
        walk(c).filter(x => x.tagName === "IMG").length === 0);
}

// --- hostile metadata is inert --------------------------------------------
{
  const hostile = {
    rel_path: "audio/x.mp3", kind: "audio", tier: "caveats",
    title: "<script>alert(1)</script>", artist: "</b><img src=x onerror=alert(1)>",
    album: "", duration_s: 10, size_bytes: 1, thumb: "", download: true,
    caveats: ["<b>not markup</b>"], subtitles: [], src: "/media/audio/x.mp3",
  };
  const n = LB.mediaItemNode(hostile);
  check("tag metadata cannot inject elements",
        walk(n).every(x => x.tagName !== "SCRIPT" && x.tagName !== "IMG"));
  check("hostile title renders as literal text",
        allText(n).includes("<script>alert(1)</script>"));
}

console.log(`\n${passes} passed, ${failures} failed`);
process.exit(failures ? 1 : 0);
