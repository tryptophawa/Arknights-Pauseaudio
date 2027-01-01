"""Local library, immutable edits and simultaneous event consolidation."""
import hashlib
import json
from pathlib import Path
import numpy as np
import soundfile as sf
from edit_timeline import SR
from overlap import mark_groups
import speed_choice

DEFAULT_FLOOR = -42.
WINDOW = SR // 20
COINCIDENCE = round(.002 * SR)


def level(x):
    """Loudest sliding 50 ms, mean-square over both channels. Silence has no dB value."""
    if not len(x):
        return None
    n = min(len(x), WINDOW)
    energy = np.einsum('ij,ij->i', x, x, dtype=np.float64)
    acc = np.empty(len(x)+1, 'd')
    acc[0] = 0.
    np.cumsum(energy, out=acc[1:])
    ms = float(np.max(acc[n:] - acc[:-n])) / (x.shape[1]*n)
    return 10.*np.log10(ms).item() if ms > 0 else None


def wave(p, folder):
    p = Path(p).resolve()
    if not p.is_relative_to(folder.resolve()) or p.suffix.lower() != '.wav':
        raise ValueError("分轨路径越过了本次识别结果目录或格式不正确")
    x, rate = sf.read(p, always_2d=True, dtype='float32')
    if rate != SR or x.shape[1] != 2 or not len(x) or not np.isfinite(x).all():
        raise ValueError(f"需要 48 kHz 双声道分轨 {p.name}")
    return x


def cache_wave(folder, x):
    """Only write new content-addressed WAVs. Never replace a recording or a user asset."""
    sub = folder/'手动音效'
    if sub.resolve().parent != folder.resolve():
        raise ValueError('手动音效路径无效')
    sub.mkdir(exist_ok=True)
    p = sub/(hashlib.sha256(x.tobytes()).hexdigest()+'.wav')
    if not p.exists():
        import tempfile
        with tempfile.NamedTemporaryFile(dir=sub, suffix='.wav', delete=False) as tmp:
            name = Path(tmp.name)
        try:
            sf.write(name, x, SR, subtype='FLOAT')
            try:
                name.rename(p)
            except FileExistsError:
                pass
        finally:
            name.unlink(missing_ok=True)
    if not np.array_equal(wave(p, folder), x):
        raise ValueError('缓存音效与模板不一致，请检查手动音效目录')
    return p.relative_to(folder).as_posix()


def describe(rel, labels):
    from matcher import LABELS, CATEGORIES
    path = Path(rel)
    name = path.stem
    return dict(template=rel, name=name, label=labels.get(rel, LABELS.get(name, '')),
                category=CATEGORIES.get(path.parent.name, path.parent.name or '自选音效'))


def catalog(root):
    from acoustics import FORMATS
    from matcher import load_labels
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('请选择音效模板文件夹')
    labels = load_labels(root)
    return [describe(p.relative_to(root).as_posix(), labels) for p in sorted(root.rglob('*'))
            if p.suffix.lower() in FORMATS and p.is_file() and not p.is_symlink()
            and p.resolve().is_relative_to(root)]


def insert(folder, settings, root, rel, source, offset, duration):
    from acoustics import decode, FORMATS
    from matcher import load_labels
    root = Path(root).resolve(strict=True)
    p = (root/rel).resolve(strict=True)
    if not p.is_relative_to(root) or not p.is_file() or p.suffix.lower() not in FORMATS:
        raise ValueError('请在当前模板库内选择音效文件')
    if not (0 <= source < duration):
        raise ValueError('添加位置应在原片画面范围内')
    x = decode(p)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    if not np.isfinite(x).all() or level(x) is None:
        raise ValueError('无法添加静音或损坏的模板')
    # Give library assets a predictable initial level, independent of mastering.
    x = np.asarray(x * (10.**((-30.-level(x))/20.)), dtype='f')
    entries = settings.setdefault('additions', [])
    event = describe(p.relative_to(root).as_posix(), load_labels(root))
    ident = max([1_000_000]+[e['id'] for e in entries])+1
    event.update(id=ident, sample=round(source*SR)-round(offset*SR), file=cache_wave(folder, x))
    entries.append(event)
    return ident


def similar(x, y):
    """Require near-identical waveforms, including phase, across the full clip."""
    n = min(len(x), len(y))
    if not n or n < max(len(x), len(y))*.98:
        return False
    dot = lambda a,b: float(np.einsum('ij,ij->', a, b, dtype=np.float64))
    norm = (dot(x,x)*dot(y,y))**.5
    return norm > 0 and dot(x[:n],y[:n]) >= .985*norm


def sum_parts(folder, e, originals_only=False):
    parts = e['_parts']
    if len(parts) == 1:
        return wave(folder/parts[0]['file'], folder)
    out = np.zeros((round(e['end']*SR)-e['sample'], 2), 'f')
    for item in parts:
        if originals_only and item['manual']:
            continue
        x = wave(folder/item['file'], folder)
        dt = item['sample'] - e['sample']
        out[dt:dt+len(x)] += x
    return out


def playback_wave(folder, event, library):
    if event['speed_changed'] or event['play_full'] or (event['has_envelope'] and not event['follow_envelope']):
        return speed_choice.reconstruct(folder,event,event['template_speed'],library,wave)
    return sum_parts(folder,event)


def prepare(folder, settings, *, receipt=False, progress=None, merge_similar=True):
    """Stable leader IDs. The loader, preview and export use identical decisions."""
    doc = json.loads((folder/'events.json').read_text(encoding='utf8'))
    arr = [dict(e, manual=False) for e in doc['events'] if e['status']=='已匹配']
    for e in settings.get('additions', []):
        if (not isinstance(e.get('sample'),int) or not isinstance(e.get('id'),int)
                or Path(e['file']).parent != Path('手动音效')):
            raise ValueError('手动音效记录无效')
        arr.append(dict(e, status='已匹配', manual=True, score=1.))
    if settings.get('library'):
        from matcher import load_labels
        labels=load_labels(Path(settings['library']))
        for e in arr:
            path=e.get('template','').replace(chr(92),'/')
            if path in labels:
                e['label']=labels[path]
    edits = settings.get('edits', {})
    if not isinstance(edits,dict) or len({e['id'] for e in arr}) != len(arr):
        raise ValueError('音频编辑或事件编号无效')
    # An old project may have muted only one member. Keep each such event
    # independent for the lifetime of the project, even after further editing.
    separate=set(settings.get('separate',[int(i) for i,e in edits.items() if 'gain_pct' in e and 'level_dbfs' not in e]))
    groups = []
    recent = []
    for i,e in enumerate(sorted(arr, key=lambda v:(v['sample'],v['id']))):
        if progress and i%40==0:
            progress(i/len(arr), f'核对同时响起的音效 {i+1} / {len(arr)}')
        x = wave(folder/e['file'],folder)
        e['start'] = e['sample']/SR
        e['end'] = (e['sample']+len(x))/SR
        # Do not hide an independently edited ID when returning to a merging preset.
        match = None
        if merge_similar and e['id'] not in separate:
            recent = [(g,y) for g,y in recent if e['sample']-g[0]['sample'] <= COINCIDENCE]
            for g,y in recent:
                if e['sample']-g[0]['sample'] >= len(y) or not similar(x,y):
                    continue
                if edits and str(max(e['id'], min(item['id'] for item in g))) in edits:
                    continue
                match = g
                break
        if match is not None:
            match.append(e)
        else:
            e['level_dbfs'] = level(x)
            groups.append([e])
            if merge_similar and e['id'] not in separate:
                recent.append((groups[-1], x))
    speed_choice.attach_history(folder,arr)
    sizes={}
    events = []
    for group in groups:
        leader = min(group,key=lambda e:e['id'])
        merged = dict(leader, sample=group[0]['sample'], start=group[0]['start'],
                      end=max(r['end'] for r in group), members=[r['id'] for r in group],
                      aliases=list(dict.fromkeys(value for r in group for value in
                          (r['name'],r.get('label','')) if value)),
                      manual=all(r['manual'] for r in group), _parts=group)
        if len(group)>1:
            x = sum_parts(folder,merged)
            merged['level_dbfs'] = level(x)
            if receipt:
                merged['file'] = cache_wave(folder,x)
        edit=edits.get(str(leader['id']),{})
        mode=edit.get('template_speed','auto')
        if mode not in speed_choice.MODES:
            raise ValueError('模板速度选项无效')
        merged['template_speed']=mode
        merged['speed_changed']=any(speed_choice.changed(part,mode) for part in group)
        merged['has_envelope']=any(bool(part.get('envelope')) for part in group)
        for flag in ('play_full','follow_envelope'):
            value=edit.get(flag,False)
            if type(value) is not bool:
                raise ValueError('播放长度和增益模式必须是开关')
            merged[flag]=value and not merged['manual']
        if receipt:
            speed_choice.annotate(merged,settings.get('library'),sizes)
            if merged['has_envelope']:
                try:
                    clean=dict(merged,play_full=False,follow_envelope=False)
                    merged['fixed_dbfs']=level(speed_choice.reconstruct(folder,clean,'auto',settings.get('library'),wave))
                except (OSError,ValueError,sf.LibsndfileError):
                    # Let a user open an old project and repair a missing library.
                    merged['fixed_dbfs']=None
            merged.pop('_parts')
        events.append(merged)
    if set(edits)-{str(e['id']) for e in events}:
        raise ValueError('编辑的事件编号与识别结果不一致，请重新载入')
    mark_groups(events, SR)
    return events
