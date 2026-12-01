// Builds PPT and PDF files from deliverable pages, in the browser. The libraries load only when a user exports.
import type { Page } from "./content";

const BRAND = "004736";
const INK = "101917";
const MUTED = "6B7280";
const SOFT = "E8F3EF";

// A page with many points is split over several slides/pages so nothing is cut off.
const POINTS_PER_SLIDE = 8;

function chunks(page: Page): Page[] {
  if (page.points.length <= POINTS_PER_SLIDE) return [page];
  const out: Page[] = [];
  for (let i = 0; i < page.points.length; i += POINTS_PER_SLIDE) {
    out.push({
      title: i === 0 ? page.title : `${page.title} (cont.)`,
      points: page.points.slice(i, i + POINTS_PER_SLIDE),
      sources: page.sources,
    });
  }
  return out;
}

export function fileName(title: string, ext: string) {
  const slug = title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  return `${slug || "deliverable"}-${new Date().toISOString().slice(0, 10)}.${ext}`;
}

const today = () => new Date().toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });

export async function exportPptx(title: string, pages: Page[]) {
  const { default: PptxGenJS } = await import("pptxgenjs");
  const pptx = new PptxGenJS();
  pptx.layout = "LAYOUT_WIDE"; // 13.33 x 7.5 in
  pptx.title = title;
  pptx.company = "Skyquest · Entopedia";

  const cover = pptx.addSlide();
  cover.background = { color: BRAND };
  cover.addText(title, { x: 0.8, y: 2.4, w: 11.7, h: 1.4, fontSize: 40, bold: true, color: "FFFFFF", fontFace: "Arial" });
  cover.addText(`Entopedia intelligence · ${today()}`, { x: 0.8, y: 3.9, w: 11.7, h: 0.6, fontSize: 18, color: SOFT, fontFace: "Arial" });

  const slides = pages.flatMap(chunks);
  slides.forEach((page, i) => {
    const slide = pptx.addSlide();
    slide.background = { color: "FFFFFF" };
    slide.addShape("rect", { x: 0, y: 0, w: 0.18, h: 7.5, fill: { color: BRAND }, line: { color: BRAND } });
    slide.addText(page.title, { x: 0.6, y: 0.35, w: 12.1, h: 0.8, fontSize: 28, bold: true, color: INK, fontFace: "Arial" });
    slide.addText(
      page.points.map((p) => ({ text: p, options: { bullet: { indent: 18 }, paraSpaceAfter: 8 } })),
      { x: 0.6, y: 1.3, w: 12.1, h: page.sources.length ? 4.9 : 5.6, fontSize: 16, color: "374151", fontFace: "Arial", valign: "top", fit: "shrink" },
    );
    if (page.sources.length) {
      slide.addText(`Sources: ${page.sources.map((s, n) => `[${n + 1}] ${s}`).join("   ")}`, {
        x: 0.6, y: 6.35, w: 11.2, h: 0.6, fontSize: 10, color: MUTED, fontFace: "Arial", valign: "top", fit: "shrink",
      });
    }
    slide.addText(`${i + 1} / ${slides.length}`, { x: 11.8, y: 6.95, w: 1.2, h: 0.35, fontSize: 10, color: MUTED, align: "right" });
  });

  await pptx.writeFile({ fileName: fileName(title, "pptx") });
}

// jsPDF's built-in fonts cover Latin-1 only, so the rupee sign and similar characters are spelled out.
const pdfText = (s: string) =>
  s.replace(/₹/g, "Rs ").replace(/[“”]/g, '"').replace(/[‘’]/g, "'").replace(/[–—]/g, "-").replace(/…/g, "...").replace(/×/g, "x");

export async function exportPdf(title: string, pages: Page[]) {
  const { jsPDF } = await import("jspdf");
  const doc = new jsPDF({ orientation: "landscape", unit: "pt", format: "a4" });
  const W = doc.internal.pageSize.getWidth();
  const H = doc.internal.pageSize.getHeight();
  const M = 48;
  const rgb = (hex: string) => [parseInt(hex.slice(0, 2), 16), parseInt(hex.slice(2, 4), 16), parseInt(hex.slice(4, 6), 16)] as const;

  doc.setFillColor(...rgb(BRAND));
  doc.rect(0, 0, W, H, "F");
  doc.setTextColor(255, 255, 255);
  doc.setFont("helvetica", "bold");
  doc.setFontSize(34);
  doc.text(doc.splitTextToSize(pdfText(title), W - 2 * M), M, H / 2 - 20);
  doc.setFont("helvetica", "normal");
  doc.setFontSize(15);
  doc.setTextColor(...rgb(SOFT));
  doc.text(`Entopedia intelligence · ${today()}`.replace("·", "-"), M, H / 2 + 24);

  const slides = pages.flatMap(chunks);
  slides.forEach((page, i) => {
    doc.addPage();
    doc.setFillColor(...rgb(BRAND));
    doc.rect(0, 0, 8, H, "F");

    doc.setFont("helvetica", "bold");
    doc.setFontSize(22);
    doc.setTextColor(...rgb(INK));
    doc.text(pdfText(page.title), M, M + 10);

    doc.setFont("helvetica", "normal");
    doc.setFontSize(12.5);
    doc.setTextColor(55, 65, 81);
    let y = M + 48;
    const bottom = H - (page.sources.length ? 90 : 50);
    for (const point of page.points) {
      const lines = doc.splitTextToSize(pdfText(point), W - 2 * M - 16) as string[];
      if (y + lines.length * 16 > bottom) {
        doc.text("...", M + 16, y);
        break;
      }
      doc.setFillColor(...rgb(BRAND));
      doc.circle(M + 4, y - 4, 2.2, "F");
      doc.text(lines, M + 16, y);
      y += lines.length * 16 + 8;
    }

    doc.setFontSize(9);
    doc.setTextColor(...rgb(MUTED));
    if (page.sources.length) {
      const src = doc.splitTextToSize(pdfText(`Sources: ${page.sources.map((s, n) => `[${n + 1}] ${s}`).join("   ")}`), W - 2 * M - 60) as string[];
      doc.text(src.slice(0, 3), M, H - 70);
    }
    doc.text(`${i + 1} / ${slides.length}`, W - M, H - 28, { align: "right" });
  });

  doc.save(fileName(title, "pdf"));
}
