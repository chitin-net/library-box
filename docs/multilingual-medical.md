# Multilingual medical content: language packs, never translation (I10)

**If a medical / legal / WASH / first-aid / protection answer is missing in a
user's language, the fix is a language-specific ZIM pack — never enabling
machine translation for that domain.**

## What the code enforces

`librarybox/i18n.py` blocks local-model translation for every policy key with
prefix `medical.`, `wash.`, `legal.`, plus `disaster.acute_life_safety`
(first aid) and `disaster.protection`. `worker.py` checks
`local_translation_allowed()` **before** the translator is ever reached, so a
blocked answer is returned untouched in the archive language. Tests:
`tests/test_p7_language.py` asserts the translator records zero calls for
these domains.

## Why this must not be "fixed"

A small local model mistranslating a dosage, a danger sign, or a legal-status
instruction is a catastrophic-severity failure that looks like a working
feature. The invariant (HANDOFF §0 I10) is deliberate: high-stakes content is
translated by humans (language packs) or by a frontier remote tier under its
own review — never by the on-box model.

## The right way to add a language

1. Ship the human-translated pack: e.g. Hesperian publishes Spanish editions;
   WikiMed exists in many languages. Add the pack's articles under the SAME
   I1 domain tag (`hesperian`, `wikimed`, …) so retrieval stays
   domain-filtered — the Spanish fixture article in
   `librarybox/fixtures/corpus/hesperian_es.html` shows the pattern.
2. The `multilingual-e5-small` embedder already retrieves across languages —
   a Spanish query finds the Spanish passage with no translation involved.
3. General/informational content (`general.info`, `agricultural.*`,
   `engineering.repair`, `disaster.coordination`) MAY be locally translated;
   that is what `LocalModelTranslator` is for.

If someone asks for "Spanish medical answers" and there is no Spanish pack
installed, the correct behavior is the current one: answer in the archive
language. Do not route around `local_translation_allowed()`.
