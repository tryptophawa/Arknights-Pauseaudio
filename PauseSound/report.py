"""生成离线中文试听报告，除了用户选中的音频，不需要加载其他文件。"""
import json
from pathlib import Path


def write_report(folder: Path, meta: dict, events: list[dict]) -> None:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    # 仅导出界面用到的字段，避免在本地报告中嵌入原始绝对路径。
    data = {k: meta[k] for k in ("duration", "elapsed", "templates", "backend", "warnings")}
    data["source"] = str(meta["source"]).replace("\\", "/").split("/")[-1]
    keys = ("id", "name", "category", "start", "end", "score", "status", "speed", "file")
    data["events"] = [dict(((key, event[key]) for key in keys), label=event.get("label", ""))
                      for event in events]
    data["unknown"] = [{k: part[k] for k in ("start", "end", "db")}
                       for part in meta.get("unknown") or []]
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
                         default=str)
    # 即使文件名包含 </script> 之类的文字，也只能作为 JSON 数据读取。
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    (folder / "报告.html").write_text(PAGE.replace("__DATA__", payload), encoding="utf-8")


PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; media-src 'self' file:">
<title>战斗音效试听报告</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f2f5f7;color:#193143;font:14px/1.6 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main,header>div{width:min(1320px,94%);margin:auto}header{background:#102537;color:#fff;padding:26px 0 24px}
h1,h2,p{margin:0}h1{font-size:25px;letter-spacing:1px}h2{font-size:17px}.bar,.meta,.controls,.filters,.stats{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.bar{justify-content:space-between}.brand{color:#65e0cd;font-size:12px;letter-spacing:2px;font-weight:bold}.stats{gap:22px}
.stats div{display:grid;color:#b2c6d3;font-size:12px}.stats b{color:white;font-size:21px;font-weight:600}
.meta{color:#bfd1da;font-size:13px;margin-top:10px;overflow-wrap:anywhere}.meta span+span{border-left:1px solid #446074;padding-left:10px}
section{background:white;border:1px solid #dfe6ea;border-radius:12px;margin-top:16px;box-shadow:0 3px 12px #12283a06}
#listen{padding:16px 20px;position:sticky;top:0;z-index:2;box-shadow:0 5px 15px #12283a0c}
.intro{color:#476272;margin-top:3px}.controls{margin-top:12px}button,input,select{font:inherit;color:inherit;background:white;border:1px solid #cdd9df;border-radius:7px;padding:7px 12px}
button,select{cursor:pointer}button{font-weight:600;white-space:nowrap}button:hover:enabled{border-color:#008477;color:#006960;background:#effbf9}
button[aria-pressed=true],button[aria-pressed=true]:hover,button.primary{background:#006f66;color:white;border-color:#006f66}
button:disabled{opacity:.42;cursor:default}button:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #46b9ad;outline-offset:2px}
#current{overflow-wrap:anywhere}#pos{accent-color:#00776e;flex:1;min-width:110px;padding:0;cursor:pointer}#stamp{font:13px Consolas,monospace;min-width:108px}
#playError,#badRange{color:#aa431c}#notes{padding:12px 16px;background:#fff7e9;border:1px solid #f4ddad;border-radius:9px;margin-top:16px;color:#87480e}
.filters,.toolbar{padding:14px 17px}.filters{border-bottom:1px solid #e7edef;gap:9px}
label{display:flex;gap:7px;align-items:center}#search{flex:1;min-width:140px}#from,#to{width:100px}
.table{overflow:auto}table{border-collapse:collapse;width:100%;white-space:nowrap;text-align:left}
th,td{padding:10px 13px;border-top:1px solid #e6ecef}th{background:#f6f9fa;color:#486273;font-size:12px}
tr[data-active=true]{background:#e6f7f3}tr[data-active=true] td:first-child{box-shadow:inset 3px 0 #007e72}
tbody tr:hover{background:#f2faf8}.clip{display:block;border:0;text-align:left;padding:0;background:none;white-space:normal;overflow-wrap:anywhere;min-width:135px;max-width:370px}
.small{color:#526b79;font-size:12px}.tag{font-size:12px;font-weight:600;background:#def4eb;color:#01604f;padding:4px 9px;border-radius:5px}
.review{color:#964800;background:#fff1d9}.actions button{padding:4px 8px;margin-right:5px;font-size:13px}
#empty{text-align:center;padding:35px 16px;color:#516875}#count{font-weight:600}.toolbar{border-top:1px solid #e5ebef}
footer{padding:15px 4px 40px;color:#526b79}#tracks button{min-width:80px}#range{color:#426072}
.raw{max-width:370px;white-space:normal;overflow-wrap:anywhere}
#unknown{padding:12px 18px 15px}#unknown summary{cursor:pointer;font-size:16px;font-weight:600}
#regions{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(265px,100%),1fr));gap:8px;margin-top:12px}
#regions button{font-size:13px;text-align:left;padding:8px 12px;white-space:normal}
#regions .small{display:block;margin-top:2px;font-weight:400}#regionPages{margin-top:10px}
@media(max-width:850px){#listen{position:static;padding:12px}.stats{gap:15px}.controls{gap:6px}.filters{padding:12px}
button,input,select{padding:6px 9px}#tracks button{min-width:auto}.intro{font-size:13px}td,th{padding:9px}header{padding:15px 0}.meta{gap:6px}}
</style></head>
<body>
<header><div><div class="bar"><div><p class="brand">明日方舟　·　音频匹配</p><h1>战斗音效试听报告</h1></div>
<div class="stats"><div>原声时长<b id="duration"></b></div><div>已匹配<b id="ok"></b></div>
<div>待核对<b id="review"></b></div><div>处理用时<b id="elapsed"></b></div></div></div>
<div class="meta"><span id="filename"></span><span id="engine"></span><span id="total"></span></div></div></header>
<main>
<div id="notes" hidden></div>
<section id="listen">
<div class="bar"><h2 id="current">选择下方事件试听</h2><span id="range"></span></div>
<p class="intro">先听原声，再切到“剩余声音”，检查想找的音效是否还听得见。前三个按钮从同一时刻开始播放。</p>
<div class="controls" id="tracks">
<button>原声</button><button>已匹配混合</button><button>剩余声音</button><button>单个估计音效</button>
<span class="small" id="explain"></span></div>
<div class="controls">
<button id="toggle" class="primary">▶ 播放</button><button id="restart">重听</button>
<input type="range" id="pos" aria-label="片段播放位置" min="0" max="1000" value="0" disabled>
<span id="stamp">0.00 / 0.00 秒</span></div>
<p id="playError" role="alert"></p></section>
<section id="unknown" hidden>
<details open><summary id="regionSummary">剩余声音较强的片段</summary>
<p class="intro">点选片段试听剩余声音，再切换“原声”对比。这里可能有尚未识别的音效，也可能是混响、录音差异或多种声音叠加。每段只标注响度，不能直接算作一个事件。</p>
<div id="regions"></div>
<div class="bar" id="regionPages"><button id="beforeRegion">上一组</button><span id="regionPage"></span><button id="afterRegion">下一组</button></div>
</details></section>
<section>
<div class="filters">
<input type="search" id="search" placeholder="搜索中文名、原名或编号" aria-label="搜索中文名、原名或编号">
<select id="category" aria-label="类别"><option value="">全部类别</option></select>
<select id="status" aria-label="核对状态"><option value="">全部状态</option><option>已匹配</option><option>待核对</option></select>
<label>时间<input type="text" id="from" placeholder="开始秒数" inputmode="decimal"></label>
<label>至<input type="text" id="to" placeholder="结束秒数" inputmode="decimal"></label>
<button id="clear">重置</button><span id="badRange" role="alert"></span></div>
<div class="bar toolbar"><span id="count" aria-live="polite"></span>
<span class="small">按开始时间排列。匹配分越高，声音越相似。分数不能直接换算成正确率。</span></div>
<div class="table"><table><thead><tr><th>开始 / 结束</th><th>音效名</th><th>类别</th><th>匹配分</th><th>速度</th><th>状态</th><th>试听</th></tr></thead>
<tbody id="rows"></tbody></table></div><p id="empty" hidden></p>
<div class="bar toolbar" id="pages"><button id="prev">上一页</button><span id="page"></span><button id="next">下一页</button></div>
</section>
<footer>“已匹配混合”包含所有已分出的估计音效。“剩余声音”保留尚未分出的内容。“待核对”仅记录候选位置，没有单独音轨。
时间筛选支持秒数和分:秒。移动报告时请同时移动整个输出文件夹。</footer>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
'use strict';
const $=id=>document.getElementById(id), data=JSON.parse($('data').textContent);
const text=(id,s)=>{$(id).textContent=s};
const events=data.events.sort((a,b)=>a.start-b.start || a.id-b.id);
const unknown=data.unknown.sort((a,b)=>a.start-b.start);
const cats=Object.assign(Object.create(null),{
 b_common:'战斗通用',p_atk:'干员攻击',p_imp:'干员命中',p_skill:'干员技能',p_aoe:'干员范围攻击',
 e_atk:'敌人攻击',e_imp:'敌人命中',e_skill:'敌人技能',e_aoe:'敌人范围攻击',e_char:'敌人动作',g_ui:'界面交互',
 voice_cn:'中文语音',voice_jp:'日文语音',voice_en:'英文语音',voice_custom:'其他语音',voice:'干员语音'});
const category=k=>cats[k]||k||'其他';
function clock(t){
 const n=Math.max(0,Math.round(t*1000));
 return String(Math.floor(n/60000)).padStart(2,'0')+':'+String(Math.floor(n/1000)%60).padStart(2,'0')+'.'+String(n%1000).padStart(3,'0');
}
function element(tag,parent,value,cls=''){
 const e=document.createElement(tag);e.textContent=value;e.className=cls;parent.appendChild(e);return e;
}
text('filename',data.source);text('engine',data.backend);text('total',Number(data.templates).toLocaleString()+' 个有效模板');
text('duration',clock(data.duration));text('elapsed',Number(data.elapsed).toFixed(2)+' 秒');
text('ok',events.filter(e=>e.status==='已匹配').length);text('review',events.filter(e=>e.status==='待核对').length);
for(const w of data.warnings||[]){$('notes').hidden=false;element('p',$('notes'),w)}
for(const k of [...new Set(events.map(e=>e.category))].sort()){
 if(k)element('option',$('category'),category(k)).value=k;
}
function localFile(path){
 if(!path||typeof path!=='string'||/[:\\\x00-\x1f]/.test(path))return '';
 const parts=path.split('/');
 if(parts.some(s=>!s||s==='.'||s==='..'))return '';
 return './'+parts.map(encodeURIComponent).join('/');
}
const tracks=['原声.wav','已匹配.wav','剩余.wav'];
const choices=[...$('tracks').querySelectorAll('button')];
let current=null, activeTrack=0, player=null, lo=0, hi=0, frame=0;
let filtered=[],page=0;const size=80;
function solo(e){return e&&e.status==='已匹配'&&localFile(e.file)}
function stop(){
 cancelAnimationFrame(frame);
 const old=player;player=null;
 if(old){old.pause();old.removeAttribute('src');old.load()}
 $('pos').disabled=true;$('pos').value=0;text('toggle','▶ 播放');text('playError','');
}
function display(){
 const elapsed=Math.max(0,Math.min(hi-lo,(player?player.currentTime:lo)-lo));
 $('pos').value=Math.round(1000*elapsed/Math.max(0.001,hi-lo));
 text('stamp',elapsed.toFixed(2)+' / '+Math.max(0,hi-lo).toFixed(2)+' 秒');
}
function update(){
 cancelAnimationFrame(frame);
 if(!player||player.readyState<1)return;
 display();
 if(player.currentTime>=hi){player.pause();text('toggle','▶ 重播')}
 else if(!player.paused)frame=requestAnimationFrame(update);
}
function resume(){
 const audio=player;
 if(!audio)return;
 if(audio.currentTime>=hi-0.001||audio.currentTime<lo)audio.currentTime=lo;
 audio.play().catch(err=>{
  if(player===audio&&err.name!=='AbortError'&&!audio.error)text('playError','播放未能开始。请点击“播放”再试。');
 });
}
function choose(e,t,play=true){
 stop();current=e;activeTrack=t;
 const one=t===3;
 lo=one?0:Math.max(0,e?Number(e.start)-.25:0);
 hi=one?Math.max(0,Number(e.end)-Number(e.start)):Math.min(data.duration,e?Number(e.end)+.25:data.duration);
 text('current',!e?'整段录音':e._region?'剩余声音较强的片段 '+e._region:'#'+e.id+'　'+(e.label||e.name));
 text('range',one?'仅听这一条音效':clock(lo)+' – '+clock(hi));
 text('explain',one?'单独音轨是估计结果。':e&&e._region?'仅代表剩余声音较强。':e&&e.status==='待核对'?'这条候选还没有分出单独音轨。':e?'前后各多听 0.25 秒。':'');
 choices.forEach((btn,i)=>{btn.disabled=i===3&&!solo(e);btn.setAttribute('aria-pressed',String(i===t))});
 document.querySelectorAll('#rows tr').forEach(row=>row.dataset.active=String(row._event===e));
 for(const b of $('regions').children)b.setAttribute('aria-pressed',String(!!e&&e._region===b._region));
 display();
 if(!play)return;
 const src=one?solo(e):localFile(tracks[t]);
 if(!src){text('playError','该事件没有可用的单独音轨。');return}
 const audio=new Audio();player=audio;audio.preload='none';
 audio.onloadedmetadata=()=>{
  if(player!==audio)return;
  if(Number.isFinite(audio.duration))hi=one?audio.duration:Math.min(hi,audio.duration);
  if(hi<=lo){stop();text('playError','这个时刻超出了音轨范围。');return}
  audio.currentTime=lo;$('pos').disabled=false;display();
 };
 audio.onplay=()=>{if(player===audio)text('toggle','Ⅱ 暂停')};
 audio.onpause=()=>{if(player===audio)text('toggle','▶ 播放')};
 audio.onplaying=audio.ontimeupdate=()=>{if(player===audio)update()};
 audio.onerror=()=>{if(player===audio){stop();text('playError','无法读取音轨，请确认文件和报告仍在同一输出文件夹。')}};
 audio.src=src;resume();
}
choices.forEach((btn,i)=>btn.onclick=()=>choose(current,i));
$('toggle').onclick=()=>{if(!player)choose(current,activeTrack);else if(player.paused)resume();else player.pause()};
$('restart').onclick=()=>choose(current,activeTrack);
$('pos').oninput=()=>{if(player){player.currentTime=lo+(hi-lo)*$('pos').value/1000;display()}};
let regionPage=0;
function showRegions(){
 const chunk=8,n=Math.ceil(unknown.length/chunk);
 $('unknown').hidden=!n;
 if(!n)return;
 text('regionSummary','剩余声音较强的片段（'+unknown.length+'）');
 $('regions').replaceChildren();
 for(let i=regionPage*chunk;i<Math.min(unknown.length,(regionPage+1)*chunk);i++){
  const u=unknown[i];
  const btn=element('button',$('regions'),'▶ '+clock(u.start)+' – '+clock(u.end));
  btn._region=i+1;
  btn.setAttribute('aria-pressed',String(!!current&&current._region===i+1));
  element('span',btn,'试听剩余声音　'+Number(u.db).toFixed(1)+' dBFS（均方根）','small');
  btn.onclick=()=>{choose({...u,_region:i+1},2);if(innerWidth<=850)$('listen').scrollIntoView()};
 }
 $('regionPages').style.display=n>1?'flex':'none';
 $('beforeRegion').disabled=regionPage===0;$('afterRegion').disabled=regionPage>=n-1;
 text('regionPage','第 '+(regionPage+1)+' / '+n+' 组');
}
$('beforeRegion').onclick=()=>{regionPage--;showRegions()};
$('afterRegion').onclick=()=>{regionPage++;showRegions()};
function rows(){
 const n=filtered.length,pages=Math.max(1,Math.ceil(n/size));
 $('rows').replaceChildren();text('count','当前显示 '+n+' / '+events.length+' 条事件');
 $('empty').hidden=n>0;text('empty',events.length?'没有符合条件的事件，请调整筛选范围。':'本次未找到匹配事件，仍可在上方试听整段声音。');
 $('prev').disabled=page===0;$('next').disabled=page>=pages-1;
 $('pages').style.display=pages>1?'flex':'none';text('page','第 '+(page+1)+' / '+pages+' 页');
 for(const e of filtered.slice(page*size,(page+1)*size)){
  const tr=element('tr',$('rows'),'');tr._event=e;tr.dataset.active=String(current===e);
  const time=element('td',tr,clock(e.start));element('div',time,clock(e.end),'small');
  const title=element('td',tr,'');element('button',title,e.label||e.name,'clip').onclick=()=>choose(e,0);
  element('div',title,'#'+e.id+(e.label&&e.label!==e.name?'　'+e.name:''),'small raw');element('td',tr,category(e.category));
  element('td',tr,Number(e.score).toFixed(3));element('td',tr,Number(e.speed).toFixed(3)+'×');
  element('span',element('td',tr,''),e.status,'tag'+(e.status==='已匹配'?'':' review'));
  const buttons=element('td',tr,'','actions');
  ['原声','混合','剩余','单独'].forEach((label,t)=>{
   const btn=element('button',buttons,label);btn.disabled=t===3&&!solo(e);
   btn.onclick=()=>{choose(e,t);if(innerWidth<=850)$('listen').scrollIntoView()};
  });
 }
}
function seconds(s,fallback){
 s=s.trim().replace('：',':');if(!s)return fallback;
 if(/^(?:\d+\.?\d*|\.\d+)$/.test(s))return Number(s);
 const m=s.match(/^(\d+):([0-5]?\d(?:\.\d+)?)$/);return m?Number(m[1])*60+Number(m[2]):NaN;
}
function filter(){
 const q=$('search').value.trim().toLowerCase(),cat=$('category').value,status=$('status').value;
 const a=seconds($('from').value,0),b=seconds($('to').value,Infinity),valid=a<=b;
 text('badRange',valid?'':'请输入正确的起止时间，如 12.5 或 01:20。');
 filtered=valid?events.filter(e=>(!cat||e.category===cat)&&(!status||e.status===status)
   && e.end>=a&&e.start<=b&&(!q||('#'+e.id+' '+e.name+' '+(e.label||'')).toLowerCase().includes(q))):[];
 page=0;rows();if(filtered.length&& !filtered.includes(current))choose(filtered[0],0,false);
}
const fields=['search','category','status','from','to'];
let pending;
fields.forEach(k=>$(k).oninput=()=>{
 clearTimeout(pending);
 if(events.length>2000&&['search','from','to'].includes(k))pending=setTimeout(filter,100);
 else filter();
});
$('clear').onclick=()=>{fields.forEach(k=>$(k).value='');filter()};
function flip(amount){page+=amount;rows();$('category').closest('section').scrollIntoView();scrollBy(0,-$('listen').offsetHeight-10)}
$('prev').onclick=()=>flip(-1);$('next').onclick=()=>flip(1);
filter();if(!current)choose(null,0,false);showRegions();
</script></body></html>
"""
