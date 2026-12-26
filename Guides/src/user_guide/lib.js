// Helpers for the STRADA User Guide (Pascal's standard: English, Arial, numbered headings 1.1.1,
// half-centimetre indent per level for headings and body text).
const fs = require("fs");
const path = require("path");
const d = require("docx");
const {
  Paragraph, TextRun, Table, TableRow, TableCell, WidthType, ShadingType, BorderStyle, AlignmentType,
  LevelFormat, HeadingLevel, PageBreak, TableOfContents, Footer, Header, PageNumber, TabStopType, ImageRun,
} = d;

const FONT = "Arial";
const ACCENT = "5B4FD3";
const INK = "1A1C2E";
const MUTED = "5F6170";
const STEP = 284;                       // 0.5 cm in DXA
const PAGE_W = 11906, MARGIN = 1134;    // A4, 2 cm margins
const CONTENT = PAGE_W - 2 * MARGIN;

let level = 0;                          // current heading depth (1..3) — body indent follows it
const bodyIndent = () => STEP * level;  // H1 body 0.5 cm, H2 body 1 cm, H3 body 1.5 cm
const headIndent = (l) => STEP * (l - 1);
let stepsInstance = 0;

// **bold** and _italic_ inline markup
function runs(text, base = {}) {
  const out = [];
  // _italic_ only between word boundaries: identifiers such as STRADA_DB_URL or q4_K_M stay as written
  const re = /(\*\*[^*]+\*\*|`[^`]+`|(?<![A-Za-z0-9])_[^_]+_(?![A-Za-z0-9]))/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(new TextRun({ text: text.slice(last, m.index), ...base }));
    const t = m[0];
    if (t.startsWith("**")) out.push(new TextRun({ text: t.slice(2, -2), bold: true, ...base }));
    else if (t.startsWith("`")) out.push(new TextRun({ text: t.slice(1, -1), font: "Consolas", ...base }));
    else out.push(new TextRun({ text: t.slice(1, -1), italics: true, ...base }));
    last = m.index + t.length;
  }
  if (last < text.length) out.push(new TextRun({ text: text.slice(last), ...base }));
  return out;
}

function H(l, text, opts = {}) {
  level = l;
  if (opts.unnumbered) {
    return [new Paragraph({ heading: HeadingLevel.HEADING_1, children: [new TextRun(text)] })];
  }
  const heading = [HeadingLevel.HEADING_1, HeadingLevel.HEADING_2, HeadingLevel.HEADING_3][l - 1];
  const out = [];
  out.push(new Paragraph({ heading, numbering: { reference: "heads", level: l - 1 }, pageBreakBefore: l === 1 && !opts.noBreak,
    indent: { left: headIndent(l) }, children: [new TextRun(text)] }));
  return out;
}
const H1 = (t, o) => H(1, t, o), H2 = (t) => H(2, t), H3 = (t) => H(3, t);

function PART(letter, title, intro) {
  level = 0;
  return [
    new Paragraph({ pageBreakBefore: true, spacing: { before: 2400, after: 240 }, children: [new TextRun({ text: `PART ${letter}`, bold: true, color: ACCENT, size: 28, font: FONT })] }),
    new Paragraph({ spacing: { after: 360 }, border: { bottom: { style: BorderStyle.SINGLE, size: 12, color: ACCENT, space: 8 } },
      children: [new TextRun({ text: title, bold: true, color: INK, size: 52, font: FONT })] }),
    ...intro.map((t) => new Paragraph({ spacing: { after: 160 }, children: runs(t, { size: 24, color: MUTED }) })),
  ];
}

const P = (text, opts = {}) => new Paragraph({ spacing: { after: 120 }, indent: { left: bodyIndent() }, children: runs(text), ...opts });

function BUL(items) {
  return items.map((t) => new Paragraph({ numbering: { reference: `bul${level}`, level: 0 }, spacing: { after: 60 }, children: runs(t) }));
}
function STEPS(items) {
  stepsInstance += 1;
  return items.map((t) => new Paragraph({ numbering: { reference: `steps${level}`, level: 0, instance: stepsInstance },
    spacing: { after: 80 }, children: runs(t) }));
}

function cell(children, width, fill, borders) {
  return new TableCell({ width: { size: width, type: WidthType.DXA }, borders,
    shading: fill ? { fill, type: ShadingType.CLEAR, color: "auto" } : undefined,
    margins: { top: 100, bottom: 100, left: 140, right: 140 }, children });
}
const NONE = { style: BorderStyle.NONE, size: 0, color: "FFFFFF" };

// Callout boxes: kind → label, colour
const KINDS = {
  learn: ["In this chapter", "EEEBFF", ACCENT],
  key: ["Key idea", "F3F1FF", ACCENT],
  example: ["Example — Datacom Group", "EEF6F1", "1BAF7A"],
  tip: ["Tip", "EEF5FD", "2A78D6"],
  warn: ["Watch out", "FDF2EC", "D95926"],
  pitfalls: ["Common pitfalls", "FDF2EC", "D95926"],
  short: ["In short", "F4F4F6", "5F6170"],
  check: ["Check your understanding", "F4F4F6", ACCENT],
};
function BOX(kind, lines, title) {
  const [label, fill, color] = KINDS[kind];
  const width = CONTENT - bodyIndent();
  const children = [new Paragraph({ spacing: { after: 80 }, children: [new TextRun({ text: title || label, bold: true, color, font: FONT })] })];
  for (const l of lines) {
    if (Array.isArray(l)) children.push(...l.map((t) => new Paragraph({ numbering: { reference: "boxbul", level: 0 }, spacing: { after: 40 }, children: runs(t) })));
    else children.push(new Paragraph({ spacing: { after: 60 }, children: runs(l) }));
  }
  return [new Table({ width: { size: width, type: WidthType.DXA }, indent: { size: bodyIndent(), type: WidthType.DXA },
    columnWidths: [width], rows: [new TableRow({ cantSplit: true, children: [cell(children, width, fill,
      { top: NONE, bottom: NONE, right: NONE, left: { style: BorderStyle.SINGLE, size: 24, color } })] })] }),
    new Paragraph({ spacing: { after: 120 }, children: [] })];
}

function TABLE(headers, rows, ratios) {
  const width = CONTENT - bodyIndent();
  const sum = ratios.reduce((a, b) => a + b, 0);
  const widths = ratios.map((r) => Math.floor((width * r) / sum));
  widths[widths.length - 1] = width - widths.slice(0, -1).reduce((a, b) => a + b, 0);
  const line = { style: BorderStyle.SINGLE, size: 4, color: "D9D9E3" };
  const borders = { top: line, bottom: line, left: line, right: line };
  const head = new TableRow({ tableHeader: true, children: headers.map((h, i) =>
    cell([new Paragraph({ children: [new TextRun({ text: h, bold: true, color: "FFFFFF", font: FONT })] })], widths[i], ACCENT, borders)) });
  const body = rows.map((r, k) => new TableRow({ cantSplit: true, children: r.map((c, i) =>
    cell([new Paragraph({ children: runs(String(c)) })], widths[i], k % 2 ? "F7F7FA" : undefined, borders)) }));
  return [new Table({ width: { size: width, type: WidthType.DXA }, indent: { size: bodyIndent(), type: WidthType.DXA },
    columnWidths: widths, rows: [head, ...body] }), new Paragraph({ spacing: { after: 120 }, children: [] })];
}

// A horizontal flow drawn as a one-row table (e.g. the strategy chain)
function FLOW(items, note) {
  const width = CONTENT - bodyIndent();
  const n = items.length * 2 - 1;
  const arrowW = 360, boxW = Math.floor((width - arrowW * (items.length - 1)) / items.length);
  const widths = [];
  const cells = [];
  items.forEach(([title, sub], i) => {
    widths.push(boxW);
    cells.push(cell([new Paragraph({ alignment: AlignmentType.CENTER, children: [new TextRun({ text: title, bold: true, color: "FFFFFF", font: FONT })] }),
      new Paragraph({ alignment: AlignmentType.CENTER, children: [new TextRun({ text: sub, color: "FFFFFF", size: 16, font: FONT })] })],
      boxW, i === 3 ? "1BAF7A" : ACCENT, { top: NONE, bottom: NONE, left: NONE, right: NONE }));
    if (i < items.length - 1) {
      widths.push(arrowW);
      cells.push(cell([new Paragraph({ alignment: AlignmentType.CENTER, children: [new TextRun({ text: "→", bold: true, color: ACCENT, size: 28, font: FONT })] })],
        arrowW, undefined, { top: NONE, bottom: NONE, left: NONE, right: NONE }));
    }
  });
  widths[widths.length - 1] = width - widths.slice(0, -1).reduce((a, b) => a + b, 0);
  const out = [new Table({ width: { size: width, type: WidthType.DXA }, indent: { size: bodyIndent(), type: WidthType.DXA },
    columnWidths: widths, rows: [new TableRow({ children: cells })] })];
  if (note) out.push(new Paragraph({ indent: { left: bodyIndent() }, spacing: { before: 60, after: 160 }, children: runs(note, { size: 18, color: MUTED, italics: true }) }));
  else out.push(new Paragraph({ spacing: { after: 120 }, children: [] }));
  return out;
}

// A screenshot of Guides/img (English interface) with its numbered caption
let figure = 0;
function SHOT(name, caption) {
  const data = fs.readFileSync(path.join(__dirname, "..", "..", "img", `${name}.png`));
  const w = data.readUInt32BE(16), h = data.readUInt32BE(20);          // PNG header
  const room = (CONTENT - bodyIndent()) / 15;                          // twips to pixels
  const scale = Math.min(room / w, 700 / h, name === "sidebar" ? 0.6 : 1);
  figure += 1;
  return [
    new Paragraph({ indent: { left: bodyIndent() }, spacing: { before: 160, after: 60, line: 240, lineRule: d.LineRuleType.AUTO }, keepNext: true, children: [new ImageRun({
      type: "png", data, transformation: { width: Math.round(w * scale), height: Math.round(h * scale) },
      altText: { title: `Figure ${figure}`, description: caption, name } })] }),
    new Paragraph({ indent: { left: bodyIndent() }, spacing: { after: 200 }, children: [
      new TextRun({ text: `Figure ${figure} — `, bold: true, size: 18, color: ACCENT, font: FONT }), ...runs(caption, { size: 18, color: MUTED, italics: true })] }),
  ];
}

function numberingConfig() {
  const cfg = [{ reference: "heads", levels: [
    { level: 0, format: LevelFormat.DECIMAL, text: "%1", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 567, hanging: 567 } } } },
    { level: 1, format: LevelFormat.DECIMAL, text: "%1.%2", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 284 + 794, hanging: 794 } } } },
    { level: 2, format: LevelFormat.DECIMAL, text: "%1.%2.%3", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 567 + 1021, hanging: 1021 } } } },
  ] }, { reference: "boxbul", levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 360, hanging: 240 } } } }] }];
  for (let l = 0; l <= 3; l++) {
    const left = STEP * l + 360;
    cfg.push({ reference: `bul${l}`, levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left, hanging: 260 } } } }] });
    cfg.push({ reference: `steps${l}`, levels: [{ level: 0, format: LevelFormat.DECIMAL, text: "%1.", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: left + 80, hanging: 340 } } } }] });
  }
  return cfg;
}

module.exports = { d, H1, H2, H3, PART, P, BUL, STEPS, BOX, TABLE, FLOW, SHOT, runs, numberingConfig, FONT, ACCENT, INK, MUTED, CONTENT, MARGIN, PAGE_W };
