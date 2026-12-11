
(function(){
  const deck=document.querySelector('.deck'); if(!deck) return;
  const slides=[...document.querySelectorAll('.slide')];
  const stage=deck.querySelector('.stage');
  let idx=0, steps=0, maxSteps=0;
  const themeLinks=[...document.querySelectorAll('link[data-theme]')];
  let themeIdx=0;
  const revealAll = new URLSearchParams(location.search).has('all');
  function fit(){ if(!stage) return; const s=Math.min(innerWidth/1280,innerHeight/720); stage.style.transform='scale('+s+')'; }
  function show(n){
    idx=(n+slides.length)%slides.length;
    slides.forEach((s,i)=>s.classList.toggle('is-active',i===idx));
    steps=0; maxSteps=slides[idx].querySelectorAll('[data-step]').length;
    refresh(); buildSteps();
  }
  function refresh(){
    const bar=deck.querySelector('.progress-bar'); if(bar) bar.style.width=((idx+1)/slides.length*100)+'%';
    const num=deck.querySelector('.slide-number'); if(num) num.textContent=(idx+1)+' / '+slides.length;
    document.querySelectorAll('.thumb').forEach((t,i)=>t.classList.toggle('is-active',i===idx));
  }
  function buildSteps(){
    const auto=document.body.classList.contains('anim-auto');
    slides[idx].querySelectorAll('[data-step]').forEach(el=>{
      const st=parseInt(el.dataset.step||'0',10);
      el.classList.toggle('shown', revealAll || auto || st<=steps);
    });
  }
  function next(){
    if(!document.body.classList.contains('anim-click')) return go(idx+1);
    const els=[...slides[idx].querySelectorAll('[data-step]')];
    const cur=Math.max(...els.filter(e=>e.classList.contains('shown')).map(e=>parseInt(e.dataset.step||'0',10)),-1);
    const max=Math.max(...els.map(e=>parseInt(e.dataset.step||'0',10)),-1);
    if(cur<max){ steps=cur+1; buildSteps(); } else go(idx+1);
  }
  function go(n){ show(n); }
  function notes(){ const o=deck.querySelector('.notes-overlay'); if(!o) return; o.classList.toggle('open'); o.innerHTML=slides[idx].querySelector('.notes')?.innerHTML||'<i>本页无口播备注</i>'; }
  function overview(){ const o=deck.querySelector('.overview'); if(!o) return; o.classList.toggle('open'); }
  function theme(){ if(!themeLinks.length) return; themeIdx=(themeIdx+1)%themeLinks.length; themeLinks.forEach((l,i)=>l.disabled=(i!==themeIdx)); }
  function readHash(){ const m=location.hash.match(/#\/(\d+)/); return m?Math.max(0,parseInt(m[1],10)-1):0; }
  addEventListener('hashchange',()=>show(readHash()));
  addEventListener('resize',fit); fit(); show(readHash());
  document.addEventListener('keydown',e=>{
    if(['ArrowRight','PageDown',' ','Enter'].includes(e.key)){e.preventDefault();next();}
    else if(['ArrowLeft','PageUp'].includes(e.key)){e.preventDefault();go(idx-1);}
    else if(e.key==='Home'){go(0);} else if(e.key==='End'){go(slides.length-1);}
    else if(e.key==='n'||e.key==='N'){notes();}
    else if(e.key==='o'||e.key==='O'){overview();}
    else if(e.key==='t'||e.key==='T'){theme();}
    else if(e.key==='f'||e.key==='F'){document.documentElement.requestFullscreen?.();}
    else if(e.key==='Escape'){document.querySelectorAll('.open').forEach(x=>x.classList.remove('open'));}
  });
  window.__deck={go,show,next,get index(){return idx;},get count(){return slides.length;}};
})();
