"""Batch and GUI entry points for the local, audio-only Arknights matcher."""
import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import sys
import time

import numpy as np
import soundfile as sf

from acoustics import APP_ROOT, SR, decode
from fitting import sample,warped
from search import search
from report import write_report
from channel_mix import capture_mode
from overlap import mark_groups


CATEGORIES = {'ambience':'战斗环境音','b_common':'通用战斗', 'p_atk':'我方攻击', 'p_imp':'我方命中', 'p_skill':'我方技能',
              'p_aoe':'我方范围音效','e_atk':'敌方攻击','e_imp':'敌方命中','e_skill':'敌方技能',
              'e_aoe':'敌方范围音效','g_ui':'界面提示','voice_cn':'普通话语音','voice_jp':'默认语音'}
LABELS = {'b_char_set':'干员部署','b_char_escape':'干员撤离','b_char_dead':'干员倒下',
          'b_ui_applypause':'暂停按钮','b_ui_applyspeedup':'加速按钮','b_ui_star':'结算星级',
          'b_ui_rewardappear':'奖励出现','b_char_tokendead':'召唤物消失','b_char_tokenset':'召唤物部署'}


def load_labels(folder):
    labels={}
    for index in ('语音索引.csv','模板中文名.csv'):
        try:
            with (folder/index).open(encoding='utf-8-sig',newline='') as f:
                for r in csv.DictReader(f):
                    title=r.get('label') if index=='模板中文名.csv' else r.get('operator','')+' · '+r.get('type','')
                    if r.get('path') and title and title.strip():
                        labels[r['path'].replace(chr(92),'/')]=title.strip()
        except (OSError, UnicodeError, csv.Error):
            continue
    return labels


def residual_regions(x):
    """Flag loud remaining material. These are listening ranges, not detections."""
    hop = SR//10
    x = np.pad(x, ((0,(-len(x))%hop),(0,0)))
    energy = np.mean(x.reshape(-1,hop*2)**2, axis=1)
    indices = np.flatnonzero(energy > 1e-4)
    groups = []
    for i in indices:
        if not groups or i-groups[-1][1] > 2 or i-groups[-1][0] >= 40:
            groups.append([int(i),int(i)])
        else:
            groups[-1][1] = int(i)
    return [dict(start=a/10,end=(b+1)/10,db=round(10*float(np.log10(energy[a:b+1].mean())),1))
            for a,b in groups]


def safe_cell(s):
    return "'"+s if isinstance(s,str) and s.startswith(('=', '+', '-', '@', '\t','\r')) else s


def write_csv(folder, rows):
    fields = {'id':'编号','status':'状态','start':'开始秒','end':'结束秒','label':'中文名','category':'分类',
              'name':'模板名','score':'匹配分','speed':'速度','gain_l':'左声道增益','gain_r':'右声道增益',
              'sample':'音轨起点采样','template_offset':'模板截去采样','template':'模板路径','file':'单独音效',
              'fold_left':'单声道混合前左侧占比'}
    with (folder/'事件表.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(fields.values())
        for row in rows:
            writer.writerow([safe_cell(row[k]) for k in fields])


def export(folder, bank, audio, residual, events, progress):
    (folder/'单独音效').mkdir(parents=True)
    labels = load_labels(bank)
    entries = []
    for i,e in enumerate(events, 1):
        if i%20==1:
            progress((i-1)/len(events),f'保存单独音效 {i} / {len(events)}')
        sl,x = e.clip(len(audio))
        rel = e.path.relative_to(bank).as_posix()
        kind = e.path.parent.name if e.path.parent != bank else '自选音效'
        filename = ''
        if e.accepted:
            filename = f'单独音效/{i:05d}_{e.path.stem[:72]}.wav'
            sf.write(folder/filename, e.waveform(x), SR, subtype='FLOAT')
        entries.append(dict(id=i, status='已匹配' if e.accepted else '待核对',
                            name=e.path.stem, template=rel, category=CATEGORIES.get(kind,kind),
                            label=labels.get(rel,LABELS.get(e.path.stem,'')),
                            start=round(sl.start/SR,8), end=round(sl.stop/SR,8), sample=sl.start,
                            template_offset=sl.start-e.pos, score=round(e.score,5),
                            gain_l=float(e.gains[0]), gain_r=float(e.gains[1]),
                            fold_left=e.fold_left, initial_speed=e.initial_speed, stop=e.stop,
                            template_samples=len(sample(e.path,1.)[0]) if e.accepted else None,
                            speed=e.speed, delay_samples=e.delay, speed_slope=e.bend,
                            precise=e.precise, envelope=e.envelope or [],file=filename))
    mark_groups(entries, SR)
    write_csv(folder, entries)
    for name,x in [('原声',audio),('已匹配',audio-residual),('剩余',residual)]:
        sf.write(folder/(name+'.wav'), x, SR, subtype='FLOAT')
    return entries


def run_job(source, bank, output, *, extended=False, progress=None, cancel=None):
    then = time.perf_counter()
    source, bank, output = [Path(p).resolve() for p in (source, bank, output)]
    def update(f,m):
        if cancel is not None and cancel.is_set():
            raise InterruptedError('用户取消')
        if progress:
            progress(f,m)
    if not source.is_file() or not bank.is_dir():
        raise ValueError('请检查原片路径和模板目录。')
    if output.is_relative_to(bank):
        raise ValueError('结果目录需要在模板库之外，以免输出文件被当成模板。')
    if source.is_relative_to(bank) and source.suffix.lower() in {'.wav','.flac','.aiff','.aif','.mp3','.ogg','.opus','.aac','.m4a'}:
        raise ValueError('原音频在模板库内，会匹配到它自身。请选择只存放独立音效的模板目录。')
    update(.005,'读取第一条音轨')
    audio = decode(source)
    if audio.shape[1] == 1:
        audio = np.repeat(audio,2,axis=1)
    if len(audio) < 960 or not np.isfinite(audio).all():
        raise ValueError('音频太短或含有无效数据。')
    update(.02, '原片共 %.2f 秒，正在检查模板库'%(len(audio)/SR))
    warnings = []
    sample.cache_clear()
    warped.cache_clear()
    history=[]
    ev,residual,count,device = search(audio,bank,extended,lambda f,m:update(.02+.90*f,m),warnings,history)
    update(.92,'整理时间线与分轨')
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    folder = output/(source.stem[:60]+'_'+stamp)
    folder.mkdir(parents=True,exist_ok=False)
    entries = export(folder,bank,audio,residual,ev,lambda f,m:update(.92+.07*f,m))
    (folder/'修订记录.json').write_text(json.dumps(history,ensure_ascii=False,allow_nan=False),encoding='utf8')
    unknown = residual_regions(residual)
    if unknown:
        unknown[-1]['end'] = min(unknown[-1]['end'],len(audio)/SR)
    energy = float(np.sum(residual**2,dtype='d') / max(1e-12,np.sum(audio**2,dtype='d')))
    if not any(e.accepted for e in ev):
        warnings.append('没有确认的音效。请检查模板版本和原片中的音量、变速情况。')
    update(.995, '生成离线试听报告')
    meta = dict(source=str(source), bank=str(bank.resolve()), version='2.5-overlap', duration=len(audio)/SR, rate=SR, templates=count, backend=device,
                channel_mode=capture_mode(audio),
                extended=extended, warnings=warnings, elapsed=round(time.perf_counter()-then,3),
                residual_energy_ratio=energy, unknown=unknown,
                matched=sum(e.accepted for e in ev), review=sum(not e.accepted for e in ev))
    write_report(folder,meta,entries)
    (folder/'events.json').write_text(json.dumps({'meta':meta,'events':entries},ensure_ascii=False,
                                                indent=2,allow_nan=False),encoding='utf-8')
    sample.cache_clear()
    warped.cache_clear()
    update(1., f'匹配 {meta["matched"]} 次，待核对 {meta["review"]} 次，用时 {meta["elapsed"]:.1f} 秒')
    return folder


def main():
    parser = argparse.ArgumentParser(description='明日方舟音效匹配')
    parser.add_argument('source', type=Path)
    parser.add_argument('--bank', type=Path,default=APP_ROOT/'模板库')
    parser.add_argument('--output',type=Path,default=APP_ROOT/'结果')
    parser.add_argument('--extended',action='store_true')
    args = parser.parse_args()
    def log(f,m):
        if sys.stdout is not None:
            print(f'{f:6.1%} {m}',flush=True)
    folder = run_job(args.source,args.bank,args.output,extended=args.extended,progress=log)
    log(1.,str(folder))


if __name__ == '__main__':
    main()
