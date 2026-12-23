/* Render REAL render-model JSON (produced by the Python pipeline) through the
 * shipped portal code and print a structural summary.
 *
 * This is the seam test: if the backend contract and the front end ever drift,
 * the summary changes and the Python test that drives this fails.
 *
 * Usage: node tests/portal_render_dump.mjs <jobs.json>
 *   jobs.json = [ {name, job}, ... ] where `job` is an /api/inbox item.
 */
import { readFileSync } from "node:fs";
import { LB, walk, classesOf, byClass, allText } from "./portal_dom_shim.mjs";

const jobs = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = [];

for (const { name, job } of jobs) {
  const node = LB.jobNode(job);
  const links = walk(node).filter(n => n.tagName === "A");
  out.push({
    name,
    badges: byClass(node, "badge").map(b => ({
      tier: classesOf(b).includes("grounded") ? "grounded" : "weak",
      label: b.textContent.trim(),
    })),
    chips: byClass(node, "chip").map(c => ({
      kind: classesOf(c).includes("contra") ? "contradicted" : "advisory",
      label: c.textContent.trim(),
    })),
    flagged_spans: byClass(node, "flag-advisory").length + byClass(node, "flag-contra").length,
    dose_inline: byClass(node, "dose-inline").length,
    dose_notice: byClass(node, "safety").map(s => s.textContent.trim()),
    open_links: links.map(a => a.getAttribute("href")),
    excerpt_quotes: byClass(node, "excerpt").map(e => e.textContent.trim()),
    excerpt_urls: byClass(node, "url").map(u => u.textContent.trim()),
    notes: byClass(node, "caretaker").map(n => n.textContent.trim()),
    answer_sections: byClass(node, "answer-block").length,
    tags: byClass(node, "tag").map(t => t.textContent.trim()),
    text: allText(node),
    element_tags: [...new Set(walk(node).map(n => n.tagName))].sort(),
  });
}

process.stdout.write(JSON.stringify(out, null, 2));
