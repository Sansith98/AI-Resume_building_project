/* print-export.js
 * Canva-style Export Modal for multi-page A4 editor
 * Requires: html2canvas, jsPDF
 * Works with pages that use .a4 as the page selector
 */

(function () {
  // ===== Config =====
  const PAGE_SELECTOR = ".a4";          // your canvas pages
  const BTN_ID = "exportPdfBtn";
  const SLOT_ID = "export-slot";        // placeholder in toolbar (right side)
  const MODAL_ID = "exportModal";
  const SCALE_FOR_PDF = 2;              // render scale (quality)
  const PDF_UNIT = "mm";
  const A4_W = 210, A4_H = 297;         // jsPDF A4 size in mm

  // ===== Styles (injected) =====
  const styles = `
  #${BTN_ID}{
    height:32px;
    padding:0 10px;
    border:1px solid #d1d5db;
    border-radius:8px;
    background:#ffffff;
    color:#111827;
    cursor:pointer;
    font-size:13px;
    display:flex;
    align-items:center;
    gap:6px;
  }
  #${BTN_ID}:hover{ filter:brightness(0.98); }
  #${BTN_ID} img{
    width:18px;
    height:18px;
    display:block;
  }


  .export-modal__backdrop{
    position:fixed; inset:0; background:rgba(0,0,0,.35); z-index:3000;
    display:flex; align-items:center; justify-content:center;
  }
  .export-modal{
    width:min(940px, 96vw); max-height:90vh; overflow:auto;
    background:#fff; border:1px solid #e5e7eb; border-radius:16px;
    box-shadow:0 20px 50px rgba(0,0,0,.18);
  }
  .export-modal__hd{
    display:flex; align-items:center; justify-content:space-between;
    padding:14px 18px; border-bottom:1px solid #e5e7eb;
  }
  .export-modal__title{ font-weight:700; font-size:16px; }
  .export-modal__bd{
    display:grid; grid-template-columns: 1fr 280px; gap:16px;
    padding:16px; align-items:start;
  }
  .export-preview{
    display:grid; grid-template-columns:repeat(auto-fill, minmax(180px, 1fr)); gap:12px;
  }
  .export-thumb{
    border:1px solid #e5e7eb; border-radius:10px; padding:8px; background:#fff;
    display:flex; flex-direction:column; gap:8px;
  }
  .export-thumb img{
    width:100%; height:auto; border:1px solid #eee; border-radius:8px; background:#fff;
  }
  .export-meta{ font-size:12px; color:#6b7280; display:flex; justify-content:space-between; }
  .export-ops{
    border:1px solid #e5e7eb; border-radius:12px; padding:12px; position:sticky; top:12px;
  }
  .export-row{ display:flex; align-items:center; justify-content:space-between; margin-bottom:10px; }
  .export-actions{ display:flex; gap:10px; margin-top:10px; }
  .btn{
    height:36px; padding:0 14px; border:1px solid #d1d5db; border-radius:8px; background:#fff; cursor:pointer; font-size:14px;
  }
  .btn.primary{ background:#0ea5e9; color:#fff; border-color:#0ea5e9; }
  .btn:hover{ filter:brightness(0.98); }
  .muted{ color:#6b7280; font-size:12px; }
  `;

  function injectStyles(css) {
    const tag = document.createElement("style");
    tag.textContent = css;
    document.head.appendChild(tag);
  }

  // ===== Modal template =====
  function buildModal() {
    const wrap = document.createElement("div");
    wrap.className = "export-modal__backdrop";
    wrap.id = MODAL_ID;
    wrap.innerHTML = `
      <div class="export-modal" role="dialog" aria-modal="true" aria-labelledby="exportTitle">
        <div class="export-modal__hd">
          <div class="export-modal__title" id="exportTitle">Print / Save as PDF</div>
          <button class="btn" id="exportCloseBtn">Close</button>
        </div>
        <div class="export-modal__bd">
          <div>
            <div class="muted" id="exportInfo">Preparing previews…</div>
            <div class="export-preview" id="exportPreview"></div>
          </div>
          <div class="export-ops">
            <div class="export-row">
              <div>Paper</div>
              <div class="muted">A4 • Portrait</div>
            </div>
            <div class="export-row">
              <label for="chkBg">Background graphics</label>
              <input type="checkbox" id="chkBg" checked />
            </div>
            <div class="export-row">
              <label for="selQuality">Quality</label>
              <select id="selQuality">
                <option value="1.5">Standard</option>
                <option value="2" selected>High</option>
                <option value="3">Ultra</option>
              </select>
            </div>
            <div class="export-actions">
              <button class="btn" id="exportCancelBtn">Cancel</button>
              <button class="btn primary" id="exportGoBtn">Download PDF</button>
            </div>
            <div class="muted" style="margin-top:8px">No browser print box—this downloads a PDF directly.</div>
          </div>
        </div>
      </div>
    `;
    return wrap;
  }

  // ===== Background helpers (computed-aware) =====
  function capturePageBg(page) {
    const cs = getComputedStyle(page);
    return {
      computedImage: cs.backgroundImage,
      computedColor: cs.backgroundColor,
      inlineImage: page.style.backgroundImage,
      inlineColor: page.style.backgroundColor
    };
  }
  function applyPlainBg(page) {
    page.style.backgroundImage = "none";
    page.style.backgroundColor = "#ffffff";
  }
  function restorePageBg(page, snap) {
    page.style.backgroundImage = snap.inlineImage || snap.computedImage;
    page.style.backgroundColor = snap.inlineColor || snap.computedColor;
  }

  // ===== Render a page to dataURL using html2canvas =====
// Render a page to dataURL using html2canvas (no blue borders in output)
async function renderPageToDataURL(page, scale, includeBg) {
  // Hide runtime UI / helpers
  const hideSelectors = [".handle", ".guide", "#marquee", "#multiBox", ".menu", "#ctxmenu"];
  const hidden = [];
  hideSelectors.forEach(sel => {
    page.querySelectorAll(sel).forEach(el => {
      hidden.push([el, el.style.display]);
      el.style.display = "none";
    });
  });

  // Snapshot page background (computed + inline)
  const bgSnap = capturePageBg(page);

  // 🔒 Snapshot & suppress borders/highlight so they don't appear in the PDF
  const hadActive = page.classList.contains("active");
  const inlineBorder   = page.style.border;
  const inlineBoxShadow= page.style.boxShadow;

  // Remove active highlight and any border/box-shadow during capture
  if (hadActive) page.classList.remove("active");
  page.style.border = "none";
  page.style.boxShadow = "none";

  // If user turned backgrounds OFF, force white bg; else keep original
  if (!includeBg) applyPlainBg(page);

  // Render
  const rect = page.getBoundingClientRect();
  const canvas = await html2canvas(page, {
    backgroundColor: includeBg ? null : "#ffffff",
    scale: scale,
    width: rect.width,
    height: rect.height,
    useCORS: true,
    allowTaint: true,
    windowWidth: document.documentElement.clientWidth,
    windowHeight: document.documentElement.clientHeight
  });

  // Restore everything we changed
  hidden.forEach(([el, disp]) => (el.style.display = disp));
  restorePageBg(page, bgSnap);

  page.style.border = inlineBorder;
  page.style.boxShadow = inlineBoxShadow;
  if (hadActive) page.classList.add("active");

  return canvas.toDataURL("image/jpeg", 0.92);
}


  // ===== Build preview thumbnails =====
  async function buildPreviews(pages, scale) {
    const list = document.getElementById("exportPreview");
    list.innerHTML = "";
    const info = document.getElementById("exportInfo");
    info.textContent = `${pages.length} page(s) detected.`;

    const thumbScale = Math.min(1, scale * 0.5);
    for (let i = 0; i < pages.length; i++) {
      const p = pages[i];
      const url = await renderPageToDataURL(p, thumbScale, true);
      const card = document.createElement("div");
      card.className = "export-thumb";
      card.innerHTML = `
        <img src="${url}" alt="Page ${i + 1} preview"/>
        <div class="export-meta"><span>Page ${i + 1}</span><span>A4</span></div>
      `;
      list.appendChild(card);
    }
  }

  // ===== Create the PDF =====
  
async function exportPDF() {
  const pages = Array.from(document.querySelectorAll(PAGE_SELECTOR));
  if (!pages.length) return;

  try{ 
    if(window.__enforceBaseA4) window.__enforceBaseA4(); 
  }catch(e){}

  const pagesWrap = document.getElementById("pages");
  const prevT = pagesWrap?.style.transform || "";
  const prevO = pagesWrap?.style.transformOrigin || "";

  if(pagesWrap){
    pagesWrap.style.transform = "none";
    pagesWrap.style.transformOrigin = "0 0";
  }

  try{
    const includeBg = document.getElementById("chkBg").checked;
    const scale = parseFloat(document.getElementById("selQuality").value) || SCALE_FOR_PDF;
    const { jsPDF } = window.jspdf;
    const pdf = new jsPDF({
      unit: PDF_UNIT,
      format: "a4",
      orientation: "portrait",
      compress: true
    });

    for (let i = 0; i < pages.length; i++){
      const img = await renderPageToDataURL(pages[i], scale, includeBg);
      pdf.addImage(img, "JPEG", 0, 0, A4_W, A4_H);
      if (i !== pages.length - 1) {
        pdf.addPage("a4", "portrait");
      }
    }

    pdf.save("document.pdf");

  } finally {
    if(pagesWrap){
      pagesWrap.style.transform = prevT;
      pagesWrap.style.transformOrigin = prevO;
    }
  }
}




  // ===== Button + Modal wiring =====
  function ensureButton() {
    const toolbar = document.getElementById("toolbar");
    if (!toolbar) return;

    let host = document.getElementById(SLOT_ID);
    if (!host) {
      host = document.createElement("div");
      host.id = SLOT_ID;
      host.style.marginLeft = "auto";
      toolbar.appendChild(host);
    }

    if (document.getElementById(BTN_ID)) return;

    const btn = document.createElement("button");
    btn.id = BTN_ID;
    btn.className = "btn btn-icon";
    btn.innerHTML = `
      <img src="/static/icons/pdf.png" class="btn-ico" alt="">
      
    `;
    host.appendChild(btn);


    btn.addEventListener("click", async () => {
      const modal = buildModal();
      document.body.appendChild(modal);

      const pages = Array.from(document.querySelectorAll(PAGE_SELECTOR));
      const scale = SCALE_FOR_PDF;
      buildPreviews(pages, scale).catch(console.error);

      const close = () => modal.remove();
      modal.querySelector("#exportCloseBtn").addEventListener("click", close);
      modal.querySelector("#exportCancelBtn").addEventListener("click", close);

      modal.querySelector("#exportGoBtn").addEventListener("click", async () => {
        const go = modal.querySelector("#exportGoBtn");
        go.disabled = true; go.textContent = "Generating…";
        try {
          await exportPDF();
          close();
        } catch (err) {
          console.error(err);
          alert("Export failed. See console for details.");
          go.disabled = false; go.textContent = "Download PDF";
        }
      });
    });
  }

  // ===== Init =====
  function ensureDeps() {
    if (!(window.html2canvas && window.jspdf)) {
      console.warn("[print-export] html2canvas and jsPDF must be loaded first.");
    }
  }
  function init() {
    injectStyles(styles);
    ensureDeps();
    ensureButton();
  }
  window.initPrintExport = init;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
