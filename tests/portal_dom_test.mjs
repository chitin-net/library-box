/* DOM tests for the portal's trust rendering (I11/I12/I13 display).
 * Run: node tests/portal_dom_test.mjs   (pytest wraps this)
 */
import { LB, walk, classesOf, byClass, allText, INNER_HTML_WRITES }
  from "./portal_dom_shim.mjs";

let failures = 0, passes = 0;
function check(name, cond, detail) {
  if (cond) { passes++; console.log("  ok   " + name); }
  else { failures++; console.log("  FAIL " + name + (detail ? " \u2014 " + detail : "")); }
}

// --- fixtures (shaped exactly like librarybox.provenance.build_render_model)
const groundedClean = {
  basis: "grounded", grounding_mode: "local_archive",
  segments: [
    { type: "prose", text: "Keep the child cool and offer small drinks often.", support: "ok", cites: [1], para: 0 },
    { type: "prose", text: "Watch for a stiff neck or trouble breathing.", support: "ok", cites: [1], para: 1 },
  ],
  sources: [{ n: 1, article_title: "Where There Is No Doctor", section_path: "Fever › Children",
              zim_article_url: "/kiwix/hesperian/A/Fever" }],
  excerpts: [], checked: true, dose_notice: null, crosscheck_flagged: false,
};

const groundedFlaggedWithDose = {
  basis: "grounded", grounding_mode: "local_archive",
  segments: [
    { type: "prose", text: "Give the child plenty of liquids.", support: "ok", cites: [1], para: 0, sent: 0 },
    { type: "prose", text: "Give", support: "advisory", cites: [1], para: 0, sent: 1 },
    { type: "dose_removed", ref: 1, sent: 1, para: 0 },
    { type: "prose", text: "every six hours [1].", support: "advisory", cites: [1], para: 0, sent: 1 },
  ],
  sources: groundedClean.sources, excerpts: [], checked: true,
  dose_notice: { ref: 1 }, crosscheck_flagged: false,
};

const weakest = {
  basis: "weakest", grounding_mode: "remote_general",
  segments: [
    { type: "prose", text: "In general this combination is considered low-risk.",
      support: "contradicted", cites: [1], para: 0 },
  ],
  sources: [], excerpts: [], checked: false, dose_notice: null, crosscheck_flagged: true,
};

const webSourced = {
  basis: "weak_sourced", grounding_mode: "remote_web_sourced",
  segments: [{ type: "prose", text: "Caution is advised.", support: "ok", cites: [], para: 0 }],
  sources: [],
  excerpts: [{ title: "Reference page", url: "https://example.org/x",
               text: "…interactions have been reported…", offline_unreachable: true }],
  checked: null, dose_notice: null, crosscheck_flagged: false,
};

const hostile = {
  basis: "grounded", grounding_mode: "local_archive",
  segments: [
    { type: "prose", text: "<script>alert('xss')</script> and <img src=x onerror=alert(1)>",
      support: "ok", cites: [], para: 0 },
    { type: "prose", text: "Fake cite [9] and </p><b>markup</b>", support: "ok", cites: [], para: 0 },
  ],
  sources: [{ n: 1, article_title: "<b>bold title</b>", section_path: "s",
              zim_article_url: "javascript:alert(1)" }],
  excerpts: [], checked: true, dose_notice: null, crosscheck_flagged: false,
};

console.log("portal DOM tests");

// 1. asymmetric: a clean answer carries no per-sentence marks at all
{
  const n = LB.answerSection(groundedClean, null);
  check("clean answer has zero chips", byClass(n, "chip").length === 0);
  check("clean answer has zero advisory underlines", byClass(n, "flag-advisory").length === 0);
  check("clean answer has zero contra underlines", byClass(n, "flag-contra").length === 0);
  check("clean answer keeps both sentences",
        allText(n).includes("Keep the child cool") && allText(n).includes("stiff neck"));
  check("clean answer renders one basis badge", byClass(n, "badge").length === 1);
  check("paragraphs preserved", walk(n).filter(x => x.tagName === "P").length === 2);
}

// 2. colour never alone: every state = glyph + text label
{
  const n = LB.answerSection(groundedFlaggedWithDose, null);
  const chips = byClass(n, "chip");
  check("a dose-split sentence is marked ONCE, not per fragment", chips.length === 1,
        "chips=" + chips.length);
  const labels = chips.length ? byClass(chips[0], "chip-label") : [];
  check("chip carries a TEXT label, not colour alone",
        labels.length === 1 && /check source/.test(labels[0].textContent),
        chips.length ? JSON.stringify(chips[0].textContent) : "no chip");
  check("chip glyph is aria-hidden (label carries meaning for AT)",
        byClass(chips[0], "g").every(g => g.getAttribute("aria-hidden") === "true"));
  check("chip is announced as a note", chips[0].getAttribute("role") === "note");
  const badge = byClass(n, "badge")[0];
  check("basis badge has glyph + text label",
        byClass(badge, "g").length === 1 && byClass(badge, "badge-label")[0].textContent.length > 8);
  check("advisory text keeps full-contrast ink (underline only, never dimmed)",
        byClass(n, "flag-advisory").length === 2 &&
        byClass(n, "flag-advisory").every(x => !/muted|dim|faded/.test(x.className)));
}

// 3. dose removal is its own family, visible inline AND as a slate notice
{
  const n = LB.answerSection(groundedFlaggedWithDose, null);
  const inline = byClass(n, "dose-inline");
  check("withheld dose is visible in the sentence (no silent gap)",
        inline.length === 1 && /amount withheld/.test(inline[0].textContent));
  const safety = byClass(n, "safety");
  check("slate dose notice rendered", safety.length === 1);
  check("dose notice points at the cited table",
        safety.length === 1 && /\[1\]/.test(safety[0].textContent));
  check("dose signal is NOT an advisory/contra confidence class",
        classesOf(inline[0]).every(c => !/advisory|contra/.test(c)));
}

// 4. contradicted: wired, renders when given, unlit today
{
  const n = LB.answerSection(weakest, null);
  const contra = byClass(n, "flag-contra");
  const chips = byClass(n, "chip").filter(c => classesOf(c).includes("contra"));
  check("contradicted class renders when a segment carries it", contra.length === 1);
  check("contradicted chip has its own text label",
        chips.length === 1 && /conflicts with/.test(chips[0].textContent));
}

// 5. basis tiers
{
  const g = LB.basisBadge("grounded", "local_archive");
  const r = LB.basisBadge("grounded", "remote_on_local_sources");
  const w = LB.basisBadge("weakest", "remote_general");
  const ws = LB.basisBadge("weak_sourced", "remote_web_sourced");
  check("grounded badge = teal class", classesOf(g).includes("grounded"));
  check("remote-on-local badge stays grounded tier, own wording",
        classesOf(r).includes("grounded") && /Reviewed against/.test(r.textContent));
  check("weakest badge = weak class", classesOf(w).includes("weak"));
  check("weak_sourced badge = weak class", classesOf(ws).includes("weak"));
  check("unknown basis falls back to weakest, never grounded",
        classesOf(LB.basisBadge("nonsense", null)).includes("weak"));
  const texts = [g, r, w, ws].map(x => x.textContent.toLowerCase());
  check("no badge claims verified/correct",
        texts.every(t => !/verified|correct|accurate|true/.test(t)), texts.join(" | "));
}

// 6. no-source answers are labeled, and unchecked support is surfaced
{
  const n = LB.answerSection(weakest, null);
  const notes = byClass(n, "caretaker").map(x => x.textContent).join(" ");
  check("weakest answer labeled not-from-this-device",
        /not from the archives on this device/i.test(notes), notes);
  check("checked:false surfaced, never a silent pass",
        byClass(n, "checked-note").length === 1);
  check("crosscheck contradiction surfaced plainly",
        /could not be matched to the archives/i.test(notes));
  const clean = LB.answerSection(groundedClean, null);
  check("checked:true adds no unchecked note", byClass(clean, "checked-note").length === 0);
}

// 7. tap-through + offline-unreachable URLs
{
  const n = LB.answerSection(groundedClean, null);
  const links = walk(n).filter(x => x.tagName === "A");
  check("on-box source renders an Open link", links.length === 1);
  check("link points at the on-box kiwix path",
        links[0].getAttribute("href") === "/kiwix/hesperian/A/Fever");
  check("link text names the action", /Open on this device/.test(links[0].textContent));

  const w = LB.answerSection(webSourced, null);
  const wlinks = walk(w).filter(x => x.tagName === "A");
  check("web excerpt URL is NOT a clickable link", wlinks.length === 0);
  check("web excerpt quoted text shown",
        /interactions have been reported/.test(allText(w)));
  check("web URL marked unreachable offline", /can’t open offline/.test(allText(w)));
}

// 8. security: model text is inert, hostile hrefs dropped
{
  INNER_HTML_WRITES.length = 0;
  const n = LB.answerSection(hostile, null);
  const nodes = walk(n);
  check("no SCRIPT element created from model text",
        nodes.every(x => x.tagName !== "SCRIPT"));
  check("no IMG/B element created from model text",
        nodes.every(x => x.tagName !== "IMG" && x.tagName !== "B" || classesOf(x).length === 0));
  check("script tag survives as literal text",
        allText(n).includes("<script>alert('xss')</script>"));
  check("fake [9] citation is inert text, not a chip",
        allText(n).includes("Fake cite [9]") && byClass(n, "chip").length === 0);
  check("hostile source title rendered as text",
        allText(n).includes("<b>bold title</b>"));
  check("javascript: source URL is not rendered as a link",
        walk(n).filter(x => x.tagName === "A").length === 0);
  check("answer text never written through innerHTML",
        INNER_HTML_WRITES.length === 0, JSON.stringify(INNER_HTML_WRITES).slice(0, 200));
}

// 9. dual view (I13e)
{
  const job = {
    policy_key: "medical.triage", state: "delivered",
    render: { local: groundedClean, remote: { ...weakest, crosscheck_flagged: false } },
  };
  const n = LB.jobNode(job);
  const sections = byClass(n, "answer-block");
  check("both answers rendered", sections.length === 2);
  const badges = byClass(n, "badge");
  check("each answer has its own basis badge", badges.length === 2);
  check("local keeps grounded badge, remote keeps weak badge",
        classesOf(badges[0]).includes("grounded") && classesOf(badges[1]).includes("weak"));
  const tags = byClass(n, "tag").map(t => t.textContent);
  check("answers are labeled first/updated",
        /First answer/.test(tags[0]) && /Updated answer/.test(tags[1]), tags.join(" | "));
  check("kept-not-replaced note present", /kept so you can compare/.test(allText(n)));
  check("local answer text still present after upgrade",
        allText(n).includes("Keep the child cool"));
}

// 9b. portal-only box: every answer carries the limited-search caveat
{
  const degraded = { ...groundedClean, retrieval_quality: "standin" };
  const n = LB.answerSection(degraded, null);
  const notes = byClass(n, "standin-note");
  check("degraded box labels the answer", notes.length === 1);
  check("caveat is about coverage, not about the quotes",
        /may have missed/.test(notes[0].textContent)
        && /really in the sources/.test(notes[0].textContent),
        notes.length ? notes[0].textContent.slice(0, 120) : "");
  check("the answer still renders its sources normally",
        byClass(n, "src").length === 1,
        "a degraded box still tells you where to read");

  const healthy = LB.answerSection({ ...groundedClean, retrieval_quality: "full" }, null);
  check("healthy box shows no such note", byClass(healthy, "standin-note").length === 0);
  const legacy = LB.answerSection(groundedClean, null);   // no field at all
  check("absent field is treated as healthy",
        byClass(legacy, "standin-note").length === 0);
}

// 10. fallback: refusals / pre-render-model jobs still show their text
{
  const n = LB.jobNode({ policy_key: "medical.triage", state: "refused",
                         answer_local: "No relevant information was found." });
  check("refusal text rendered", /No relevant information/.test(allText(n)));
  check("refusal carries no basis badge", byClass(n, "badge").length === 0);
  const waiting = LB.jobNode({ policy_key: "general.info", state: "queued" });
  check("queued job shows waiting", /waiting/.test(allText(waiting)));
}

console.log(`\n${passes} passed, ${failures} failed`);
process.exit(failures ? 1 : 0);
