// Injected into the deck page by qa_check.py to measure real DOM geometry.
(function () {
  const W = 1280, H = 720;
  const slides = [...document.querySelectorAll('.slide')];
  const result = { slides: [], errors: [], warnings: [] };
  slides.forEach((sl, i) => {
    const n = i + 1;
    const base = sl.getBoundingClientRect();
    const items = [];
    sl.querySelectorAll('.slide-content .el').forEach(el => {
      const r = el.getBoundingClientRect();
      const rel = {
        x: +(r.left - base.left).toFixed(1), y: +(r.top - base.top).toFixed(1),
        w: +r.width.toFixed(1), h: +r.height.toFixed(1),
        tag: el.tagName.toLowerCase(), cls: el.className,
        step: el.dataset.step ?? null, role: el.dataset.role ?? null
      };
      const overflowX = rel.x < -1 || rel.x + rel.w > W + 1;
      const overflowY = rel.y < -1 || rel.y + rel.h > H + 1;
      if ((overflowX || overflowY) && rel.role !== 'background') {
        result.errors.push(`第 ${n} 页元素越界: ${rel.cls} @${rel.x},${rel.y} ${rel.w}x${rel.h}`);
      }
      // text overflow: content taller/wider than its own box
      if (el.classList.contains('text')) {
        const cs = getComputedStyle(el);
        const sh = el.scrollHeight, ch = el.clientHeight;
        const sw = el.scrollWidth, cw = el.clientWidth;
        if (sh > ch + 3 || sw > cw + 3) {
          result.errors.push(`第 ${n} 页文字溢出: ${el.textContent.slice(0, 24)} (${sw}x${sh} in ${cw}x${ch})`);
        }
        const fs = parseFloat(cs.fontSize);
        if (fs < 9) result.warnings.push(`第 ${n} 页字号偏小: ${fs.toFixed(1)}px`);
      }
      items.push(rel);
    });
    // pairwise overlap of text elements (ignore intentional background/card overlap)
    const texts = items.filter(x => x.tag === 'div' && String(x.cls).includes('text'));
    for (let a = 0; a < texts.length; a++) {
      for (let b = a + 1; b < texts.length; b++) {
        const A = texts[a], B = texts[b];
        const ox = Math.min(A.x + A.w, B.x + B.w) - Math.max(A.x, B.x);
        const oy = Math.min(A.y + A.h, B.y + B.h) - Math.max(A.y, B.y);
        if (ox > 12 && oy > 12) {
          result.warnings.push(`第 ${n} 页文本框重叠 ${ox.toFixed(0)}x${oy.toFixed(0)}`);
        }
      }
    }
    result.slides.push({ n, layout: sl.dataset.layout || '', master: sl.dataset.master || '', elements: items.length,
                         notes: !!sl.querySelector('.notes') });
  });
  window.__qaResult = result;
  return result;
})();
