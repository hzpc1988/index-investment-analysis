# -*- coding: utf-8 -*-
"""统一报告主题：让三份单文件报告保持同一套视觉与交互。"""

CSS = r"""
/* ===== dsh report theme v1 ===== */
:root{
  --paper:#f4efe4; --paper-2:#efe8da; --card:#fffdf8; --card-2:#faf6ec;
  --ink:#17231d; --ink-2:#33443a; --muted:#6f7b71;
  --line:rgba(26,47,35,.13); --line-strong:rgba(26,47,35,.24);
  --accent:#176b49; --accent-2:#2c8a61; --gold:#a9793d;
  --good:#176b49; --warn:#a66a1d; --bad:#b2443c;
  --shadow:0 18px 48px rgba(40,38,27,.08),0 2px 8px rgba(40,38,27,.04);
}
html{scroll-behavior:smooth}
body{
  background:
    radial-gradient(1200px 680px at 8% -12%,#e6efdd 0%,transparent 58%),
    radial-gradient(950px 520px at 100% 0%,#f4e6d2 0%,transparent 56%),
    var(--paper)!important;
  color:var(--ink)!important;
  font:15px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans CJK SC","Microsoft YaHei",sans-serif!important;
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility
}
.wrap{max-width:1480px!important;margin:0 auto!important;padding:42px 32px 96px!important}
h1{
  font-family:Georgia,"Songti SC","Noto Serif CJK SC",serif!important;
  font-size:clamp(32px,4.2vw,54px)!important;line-height:1.08!important;
  letter-spacing:-1.3px!important;color:#13251b!important;margin:0 0 12px!important
}
h2{font-family:Georgia,"Songti SC",serif!important;font-size:clamp(22px,2.2vw,30px)!important;
  letter-spacing:-.4px!important;color:#17281d!important;margin:0!important}
h3{letter-spacing:-.2px}
p{color:var(--ink-2)}
a{color:var(--accent);text-decoration-color:rgba(23,107,73,.35)}
.eyebrow{font-size:10.5px!important;letter-spacing:.22em!important;color:var(--gold)!important;
  font-weight:800!important;text-transform:uppercase}
.top,.hero{margin:0 0 26px!important;padding:0 0 24px!important;border-bottom:1px solid var(--line)!important}
.top .sub,.hero p{color:var(--muted)!important;font-size:13.5px!important;max-width:1050px}
.top .date,.hero-date{background:#e7efe4!important;color:#2b5c43!important;border:1px solid #cfddd1!important;
  border-radius:999px!important;padding:5px 12px!important;font-size:12px!important;font-weight:700!important;
  letter-spacing:.02em}
.kpis,.meta{display:grid!important;grid-template-columns:repeat(auto-fit,minmax(160px,1fr))!important;gap:12px!important;margin:18px 0 24px!important}
.kpi,.card{
  background:var(--card)!important;border:1px solid var(--line)!important;border-radius:16px!important;
  padding:15px 17px!important;box-shadow:0 5px 16px rgba(40,38,27,.045)!important;
  min-height:78px;display:flex!important;flex-direction:column!important;justify-content:space-between!important
}
.kpi b,.card b{font-size:11.5px!important;color:var(--muted)!important;letter-spacing:.03em;font-weight:700!important}
.kpi strong,.card span{font-family:Georgia,"Songti SC",serif!important;font-size:29px!important;
  line-height:1.05!important;color:var(--ink)!important;font-weight:600!important;font-variant-numeric:tabular-nums}
.kpi.good,.kpi.warn{border-top:3px solid var(--accent)!important}
.kpi.warn{border-top-color:var(--warn)!important}
.hold-strip{
  background:linear-gradient(135deg,#fbf7ec,#f5efe1)!important;border:1px solid var(--line)!important;
  border-radius:16px!important;padding:15px 18px!important;display:flex!important;gap:18px!important;
  flex-wrap:wrap!important;align-items:center!important;box-shadow:0 6px 20px rgba(40,38,27,.04)!important
}
.hold-strip b{color:var(--accent)!important;font-size:14px!important}
.hold-strip span{font-size:12.5px!important;color:var(--ink-2)}
.section,.panel{
  background:rgba(255,253,248,.88)!important;border:1px solid var(--line)!important;
  border-radius:22px!important;padding:26px!important;margin:24px 0!important;box-shadow:var(--shadow)!important
}
.section h2,.panel-head h2{display:flex;align-items:center;gap:10px}
.section h2:after,.panel-head h2:after{content:"";flex:1;height:1px;background:var(--line);margin-left:8px}
.count{display:inline-flex;align-items:center;justify-content:center;min-width:28px;height:24px;
  border-radius:999px;background:#e6efe6;color:var(--accent);font:700 12px/1 sans-serif;padding:0 8px}
.table-wrap{overflow:auto!important;border:1px solid var(--line)!important;border-radius:14px!important;
  background:#fffdf9!important;max-height:calc(100vh - 270px)!important;box-shadow:inset 0 1px 0 rgba(255,255,255,.7)}
.table-wrap:after{content:"";display:block;height:8px}
table{border-collapse:separate!important;border-spacing:0!important;width:100%!important}
thead th{position:sticky!important;top:0!important;z-index:4!important;
  background:#f4f0e5!important;color:#3d4f43!important;font-size:11.5px!important;letter-spacing:.04em!important;
  text-transform:none!important;border-bottom:1px solid var(--line-strong)!important;padding:12px 13px!important}
tbody td{padding:12px 13px!important;border-bottom:1px solid rgba(26,47,35,.08)!important;
  vertical-align:top!important;font-size:13.5px!important;line-height:1.55!important;color:var(--ink-2)!important}
tbody tr:nth-child(even){background:rgba(246,241,231,.42)!important}
tbody tr:hover{background:#edf4ea!important}
tbody tr:last-child td{border-bottom:0!important}
td.rk{font-family:Georgia,serif!important;font-size:17px!important;color:var(--gold)!important;font-weight:700!important}
td.ra{white-space:nowrap!important}
td.ra:before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--accent);margin-right:6px;vertical-align:1px}
td.rn{color:var(--ink)!important;font-weight:600!important}
td.rc{color:var(--muted)!important;font-size:11px!important;font-weight:500!important;letter-spacing:.02em}
td.rh{color:var(--muted)!important;font-size:12px!important}
td b{color:var(--accent)!important;font-variant-numeric:tabular-nums}
table.rankcalc td:nth-child(5) b{display:inline-block;background:#e7f2e7;border-radius:8px;padding:3px 7px}
table.rankcalc th:first-child,table.rankcalc td:first-child{position:sticky;left:0;background:#fffdf9;z-index:3}
table.rankcalc tbody tr:hover td:first-child{background:#edf4ea}
.sub{color:var(--muted)!important;font-size:12.5px!important;line-height:1.7!important}
.list-toggle{all:unset;cursor:pointer;font-family:Georgia,"Songti SC",serif;font-size:clamp(22px,2.2vw,30px);
  letter-spacing:-.4px;color:#17281d;display:flex;align-items:center;gap:10px}
.list-toggle:after{content:"⌄";font:600 18px sans-serif;color:var(--gold);transition:transform .2s}
.list-toggle[aria-expanded="false"]:after{transform:rotate(-90deg)}
.filter,.toolbar,.tabs{font-family:inherit!important}
button{font-family:inherit!important}
.rank-panel{display:none}
.rank-panel.on{display:block}
details summary{cursor:pointer;color:var(--accent);font-weight:700}
::selection{background:#cfe3cd;color:#10291a}
::-webkit-scrollbar{height:11px;width:11px}
::-webkit-scrollbar-thumb{background:#c9d2c8;border:3px solid var(--card);border-radius:20px}
::-webkit-scrollbar-track{background:transparent}
.theme-progress{position:fixed;top:0;left:0;height:3px;background:var(--accent);z-index:99;width:0;transition:width .1s linear}
.theme-top{position:fixed;right:22px;bottom:22px;z-index:20;width:38px;height:38px;border-radius:50%;
  border:1px solid var(--line);background:var(--card);color:var(--ink);font-size:18px;cursor:pointer;
  box-shadow:0 8px 24px rgba(30,45,35,.14);opacity:0;pointer-events:none;transition:opacity .2s}
.theme-top.show{opacity:1;pointer-events:auto}
@media(max-width:820px){
  .wrap{padding:24px 14px 70px!important}
  .section,.panel{padding:18px!important;border-radius:16px!important}
  .kpis,.meta{grid-template-columns:repeat(2,1fr)!important}
  .table-wrap{max-height:none!important}
  h1{font-size:32px!important}
}
@media print{
  .theme-top,.theme-progress,.tabs,.range{display:none!important}
  .wrap{max-width:none!important;padding:0!important}
  .section,.panel,.kpi,.card{box-shadow:none!important}
  body{background:#fff!important}
}
"""

JS = r"""
(function(){
  if (window.__reportTheme) return; window.__reportTheme = true;
  var bar = document.createElement('div'); bar.className='theme-progress'; document.body.appendChild(bar);
  var top = document.createElement('button'); top.className='theme-top'; top.type='button';
  top.setAttribute('aria-label','回到顶部'); top.textContent='↑'; document.body.appendChild(top);
  function onScroll(){
    var h = document.documentElement.scrollHeight - window.innerHeight;
    bar.style.width = h > 0 ? Math.min(100, window.scrollY / h * 100) + '%' : '0%';
    top.classList.toggle('show', window.scrollY > 500);
  }
  document.addEventListener('scroll', onScroll, {passive:true}); onScroll();
  top.addEventListener('click', function(){ window.scrollTo({top:0, behavior:'smooth'}); });
  document.querySelectorAll('table').forEach(function(t){
    var wrap = t.closest('.table-wrap');
    if (wrap && t.scrollWidth > wrap.clientWidth + 8) {
      wrap.setAttribute('title','左右滑动查看更多列');
    }
  });
})();
"""
