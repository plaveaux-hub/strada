const fs = require("fs");
const L = require("./lib");
const { d, FONT, ACCENT, INK, MUTED, MARGIN } = L;
const { Document, Packer, Paragraph, TextRun, AlignmentType, TableOfContents, Footer, Header, PageNumber, PageBreak, BorderStyle } = d;

const cover = [
  new Paragraph({ spacing: { before: 2600, after: 360, line: 240 }, children: [new TextRun({ text: "STRADA", bold: true, size: 96, color: ACCENT, font: FONT })] }),
  new Paragraph({ spacing: { after: 200 }, children: [new TextRun({ text: "User Guide", size: 56, color: INK, font: FONT })] }),
  new Paragraph({ spacing: { after: 600 }, border: { bottom: { style: BorderStyle.SINGLE, size: 12, color: ACCENT, space: 8 } },
    children: [new TextRun({ text: "Strategic Trajectory and Risk Arbitration for Data Assets", italics: true, size: 26, color: MUTED, font: FONT })] }),
  new Paragraph({ spacing: { after: 120 }, children: [new TextRun({ text: "From your organisation as it is to a roadmap you can defend — learn STRADA step by step.", size: 24, color: INK, font: FONT })] }),
  new Paragraph({ spacing: { before: 2400, after: 80 }, children: [new TextRun({ text: "Version 1.00 RC1 · December 2026", size: 22, color: MUTED, font: FONT })] }),
  new Paragraph({ children: [new TextRun({ text: "Built on the Data Operating Model (DOM) framework · Pascal Laveaux", size: 22, color: MUTED, font: FONT })] }),
  new Paragraph({ children: [new PageBreak()] }),
  new Paragraph({ spacing: { after: 240 }, children: [new TextRun({ text: "Contents", bold: true, size: 36, color: INK, font: FONT })] }),
  new TableOfContents("Contents", { hyperlink: true, headingStyleRange: "1-2" }),
  new Paragraph({ spacing: { before: 200 }, children: [new TextRun({ text: "In Word, right-click the table and choose Update Field to refresh the page numbers.", italics: true, size: 18, color: MUTED, font: FONT })] }),
];

const body = [...require("./part_ab")(), ...require("./part_c")(), ...require("./part_de")()];
const end = [
  new Paragraph({ spacing: { before: 600 }, alignment: AlignmentType.CENTER, children: [new TextRun({ text: "— End of the STRADA User Guide —", color: MUTED, font: FONT })] }),
  new Paragraph({ alignment: AlignmentType.CENTER, children: [new TextRun({ text: "© 2026 Pascal Laveaux · All rights reserved", size: 18, color: MUTED, font: FONT })] }),
];

const H = (size, before, after, color) => ({ run: { font: FONT, size, bold: true, color }, paragraph: { spacing: { before, after }, keepNext: true, keepLines: true } });
const doc = new Document({
  features: { updateFields: true },
  creator: "Pascal Laveaux", title: "STRADA User Guide", description: "STRADA v1.00 RC1 user guide",
  styles: {
    default: { document: { run: { font: FONT, size: 21, color: INK }, paragraph: { spacing: { line: 276 } } } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true, ...H(34, 120, 240, ACCENT), paragraph: { spacing: { before: 120, after: 240 }, keepNext: true, keepLines: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true, ...H(27, 320, 140, INK), paragraph: { spacing: { before: 320, after: 140 }, keepNext: true, keepLines: true, outlineLevel: 1 } },
      { id: "Heading3", name: "Heading 3", basedOn: "Normal", next: "Normal", quickFormat: true, ...H(23, 240, 100, INK), paragraph: { spacing: { before: 240, after: 100 }, keepNext: true, keepLines: true, outlineLevel: 2 } },
    ],
  },
  numbering: { config: L.numberingConfig() },
  sections: [{
    properties: { page: { size: { width: 11906, height: 16838 }, margin: { top: MARGIN, bottom: MARGIN, left: MARGIN, right: MARGIN } } },
    headers: { default: new Header({ children: [new Paragraph({ alignment: AlignmentType.RIGHT, children: [new TextRun({ text: "STRADA User Guide · v1.00 RC1", size: 16, color: MUTED, font: FONT })] })] }) },
    footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER, children: [new TextRun({ children: [PageNumber.CURRENT], size: 16, color: MUTED, font: FONT })] })] }) },
    children: [...cover, ...body, ...end],
  }],
});
Packer.toBuffer(doc).then((b) => { fs.writeFileSync(process.argv[2] || "out.docx", b); console.log("written"); });
