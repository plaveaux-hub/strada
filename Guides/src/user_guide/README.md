# STRADA User Guide — source

The guide is generated from these files with the `docx` npm package (Pascal's standard: English, Arial,
headings numbered 1.1.1, half-centimetre indent per level). The screenshots are the PNG files of `Guides/img` (English interface,
"Petronor — Showcase" project, fictitious people); `SHOT(name, caption)` inserts one with its number.

    npm install docx
    node build.js ../../STRADA_User_Guide_v100RC1.docx

- `lib.js` — styles and building blocks (headings, boxes, tables, flows, screenshots).
- `part_ab.js` — How to use this guide; Part A (Understand); Part B (Get started).
- `part_c.js` — Part C (Do the work): chain, evidence, assessment, diagnosis, anticipation, decisions, plan, ExCom.
- `part_de.js` — Part D (role playbooks); Part E (reference).

To change a screenshot, replace its PNG under the same name and generate the guide again.
