"""Write a local, read-only inspection page. Playback does not contact a server."""
from pathlib import Path
import html,json
def overview(folder,plan,raw):
    esc=lambda s:html.escape(str(s),quote=True)
    fps=plan['fps'];done=(folder/'成片.mp4').is_file()
    tail=plan.get('tail_frames',0)
    hold=f'　·　为保留尾音，片尾定格 {tail} 帧（{tail/fps:.3f} 秒）' if tail else ''
    rows=[]
    for i,(a,b) in enumerate(plan['cuts']):
        kinds=sorted({str(s.get('type','')) for s in raw.get('segments',[]) if s['end']>a and s['start']<b})
        dest=next((s['out_start'] for s in plan['spans'] if s['start']>=b),plan['output_frames']-tail)
        label='、'.join(kinds) or '手动'
        if '杂鱼' in label:label+=' · 请复核'
        rows.append(f'<tr><td>{i+1}</td><td>{esc(label)}</td><td>{a/fps:.4f} 至 {b/fps:.4f}</td><td>{b-a} 帧</td><td>{dest/fps:.4f} 秒</td><td><button onclick="seek({a/fps},{dest/fps})">回看前后</button></td></tr>')
    rates=''.join(f'<li>原片 {a:g} 至 {b:g} 秒　× {rate:g}</li>' for a,b,rate in plan['speeds'])
    views='<div>原片<video id="src" controls preload="metadata" src="'+esc(Path(plan['source']).as_uri())+'"></video></div>'
    extra=''
    if done:
        views+='<div>成片<video id="dest" controls preload="metadata" src="成片.mp4"></video></div>'
        report=(Path(plan['recognition'])/'报告.html').as_uri()
        extra=f'<p><a href="成片.mp4">播放成片</a>　<a href="成片混音.wav">未压缩混音</a>　<a href="声音去向.csv">声音去向</a>　<a href="{esc(report)}">逐声分轨</a></p>'
    body=f"""<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>PauseSound · 剪点核对</title>
    <style>body{{max-width:1050px;margin:auto;padding:18px 22px;background:#edf2f5;color:#1a3348;font:16px/1.65 system-ui,'Microsoft YaHei',sans-serif}}section{{background:white;padding:20px;border-radius:14px;margin:12px 0;overflow:auto}}.views{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}}video{{width:100%;max-height:36vh;display:block;background:#163248}}button{{border:none;background:#08675f;color:white;cursor:pointer;padding:7px 13px;border-radius:5px}}a{{color:#006f68}}table{{border-collapse:collapse;width:100%;text-align:left;white-space:nowrap}}td,th{{padding:8px;border-bottom:1px solid #dae3e8}}small{{color:#517184}}h2{{font-size:19px;margin:0}}</style>
    <h1>PauseSound　剪点核对</h1><p>{esc(Path(plan['source']).name)}　·　{plan['frames']/fps:.3f} 秒 → {plan['output_frames']/fps:.3f} 秒　·　{len(rows)} 个删除区间{hold}</p>
    <section id="players"><div class="views">{views}</div>{extra}
    <small>点下表的回看按钮，两边会定位到切口前约一秒。请分别播放。浏览器无法解码原片时可用本地播放器核对。</small></section>
    <section><h2>按原片时间变速</h2><ul>{rates or '<li>未设置变速</li>'}</ul>
    <h2>实际剪掉的区间</h2><p>结束帧保留。想撤销某处自动剪切，可在 sound_rules.py 的 KEEP 填入原片起止秒数。操作界面、接管提示和战斗结束前的片段值得单独核查。</p>
    <table><tr><th>序号</th><th>PauseMeow 分类</th><th>原片秒数</th><th>删除量</th><th>成片位置</th><th></th></tr>{''.join(rows)}</table>
    <p><a href="时间线.json">时间线</a>　<a href="规则快照.txt">本次规则</a></p></section>
    <script>function seek(a,b){{for(const [id,t] of [['src',a],['dest',b]]){{const p=document.getElementById(id);if(p){{p.pause();p.currentTime=Math.max(0,t-1)}}}}document.getElementById('players').scrollIntoView()}}</script></html>"""
    (folder/'剪点核对.html').write_text(body,encoding='utf8')
if __name__=='__main__':
    import sys
    for arg in sys.argv[1:]:
        folder=Path(arg)
        data=lambda f:json.loads((folder/f).read_text(encoding='utf8'))
        overview(folder,data('时间线.json'),data('暂停检测.json') if (folder/'暂停检测.json').exists() else {})
