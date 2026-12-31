"""Build an optional, local-only Chinese display index from user-provided tables.

Usage: python template_names.py <bank> <unpack-root> [--evidence names.json]
The mixer never needs the unpack directory. This tool only reads plain exported
table fields and identifies labels. It never modifies a template or existing index.
"""
from collections import defaultdict
from pathlib import Path
import argparse
import csv
import json
import re
import struct

# Supplemental identity lookups where the local character table predates a unit.
# The original IDs remain available in the label evidence and in the editor.
EXTRA = {
    'char_4152_morphs': ('莫菲丝','https://arknights.wiki.gg/wiki/Morpheus'),
    'char_4241_renatu': ('初旬','https://arknights.wiki.gg/wiki/Renature'),
    'char_4240_roland': ('罗兰','https://arknights.wiki.gg/wiki/Roland'),
    'char_1001_amiya2': ('阿米娅（近卫）','https://arknights.wiki.gg/wiki/Amiya/Guard'),
    'char_1037_amiya3': ('阿米娅（医疗）','https://arknights.wiki.gg/wiki/Amiya/Medic'),
}
COMMON = {
    'b_ui_applypause':'暂停按钮', 'b_ui_applyspeedup':'加速按钮', 'b_ui_getcast':'费用变化',
    'b_ui_alarmenter':'敌人进入目标点警报', 'b_char_atkboost':'共用 · 技能强化',
    'b_char_set':'干员部署','b_char_escape':'干员撤离','b_char_dead':'干员倒下',
    'b_enemy_dead_n':'共用 · 敌人倒下','b_ui_star':'结算星级','b_ui_rewardappear':'奖励出现',
    'b_char_tokendead':'召唤物消失','b_char_tokenset':'召唤物部署','b_char_waterharm':'水元素效果',
    'g_ui_tick':'数字跳动','g_ui_tickshort':'短数字跳动','g_ui_item':'物品提示',
    'g_ui_chapter':'界面 · 章节提示','g_ui_gamestart':'界面 · 开始提示',
    'e_skill_icefreeze_u':'共用 · 冻结效果','e_atk_speedup':'共用 · 加速效果',
    'e_atk_hatchet_n':'共用 · 手斧攻击','e_imp_hatchet_n':'共用 · 手斧命中',
    'e_atk_lasersaber_n':'共用 · 光剑攻击','e_imp_mace_n':'共用 · 钉锤命中',
    'e_atk_bigaxe_n':'共用 · 巨斧攻击','e_imp_bigaxe_n':'共用 · 巨斧命中',
    'g_ui_tickdown':'界面 · 倒计时','g_ui_adsorption':'界面 · 吸附提示',
    'e_imp_evilhammer_n':'共用 · 重锤命中','b_char_tactboost':'共用 · 战术强化',
}
KINDS = {
    'p_atk':'我方攻击','p_imp':'我方命中','p_skill':'我方技能','p_aoe':'我方范围效果',
    'e_atk':'敌方攻击','e_imp':'敌方命中','e_skill':'敌方技能','e_aoe':'敌方范围效果',
    'e_char':'敌方动作','b_common':'战斗提示','ambience':'战斗环境音','g_ui':'界面提示',
    'voice_cn':'普通话语音','voice_jp':'默认语音',
}
ACTIONS = {
    'ON_ABILITY_START':'攻击起手','ON_ABILITY_ON':'攻击发动','ON_ABILITY_HIT':'攻击命中',
    'ON_ABILITY_END':'动作结束','ON_PROJECTILE_HIT':'弹道命中','ON_PROJECTILE_BORN':'弹道发射',
    'ON_PROJECTILE_REACH':'弹道到达','ON_PROJECTILE_STOP':'弹道停止',
    'ON_UNIT_BORN':'登场','ON_UNIT_DEAD':'退场','ON_BUFF_START':'状态生效',
    'ON_BUFF_FINISH':'状态结束','ON_BUFF_TRIGGER':'状态触发','ON_BUFF_SHOW_EFFECT':'状态效果',
    'ON_SKILL_START':'技能开启','ON_SKILL_FINISH':'技能结束','ON_SKILL_SPECIAL_POINT':'技能效果',
    'ON_SPINE_EVENT_TRIGGER':'动作音效','ON_BOSS_ENTER':'首领登场',
    'ON_ABILITY_ATTACK_FINISH':'攻击结束','ON_ABILITY_CHECK_POINT':'攻击节点',
}
VOICE = dict(enumerate(('行动出发','行动开始','选中1','选中2','部署1','部署2',
                        '作战1','作战2','作战3','作战4'),19))


def pairs(raw):
    """Walk the flatbuffer vector, never pair adjacent strings in a byte dump."""
    def u(p):
        return struct.unpack_from('<I',raw,p)[0]
    def ptr(p):
        return u(p)+p
    def slot(t,k):
        v=t-struct.unpack_from('<i',raw,t)[0]
        if struct.unpack_from('<H',raw,v)[0]<6+2*k:return None
        delta=struct.unpack_from('<H',raw,v+4+2*k)[0]
        return t+delta if delta else None
    def items(p):
        if not p:return
        a=ptr(p)
        if u(a)>len(raw)//4:raise ValueError('音效向量长度异常')
        for k in range(u(a)):yield ptr(a+4+4*k)
    def string(p):
        if not p:return ''
        a=ptr(p)
        if u(a)>4096:raise ValueError('音效名称长度异常')
        return raw[a+4:a+4+u(a)].decode('utf8')
    for row in items(slot(ptr(128),1)):
        signal=string(slot(row,5))
        for clip in items(slot(row,0)):
            name=string(slot(clip,0))
            if signal and name.startswith('Audio/Sound_Beta_2/'):
                yield name.rsplit('/',1)[-1].lower(),signal,row,clip


def read(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))


def label_for(path, signals, chars, code, skills, enemies):
    stem=path.stem.lower()
    kind=KINDS.get(path.parent.name, '音效')
    if stem in COMMON:return COMMON[stem],'常用译名'
    who=set()
    act=set()
    skill=set()
    for key in signals:
        parts=key.split('.',2)
        if len(parts)<2:continue
        if parts[1] in ACTIONS:act.add(ACTIONS[parts[1]])
        subject=parts[2] if len(parts)>2 else ''
        sid=subject.split('.')[0].split('[')[0]
        if sid.startswith('skchr_') and sid in skills:skill.add(skills[sid])
        # Exact unit, token or skill owner, or a unique matching projectile code.
        if sid in chars:who.add(chars[sid])
        elif sid in enemies:who.add(enemies[sid])
        else:
            m=re.search(r'^(?:projectile_chr_|skchr_|token_\d+_|char_\d+_)([a-z0-9]+)(?:_|$)',sid)
            if m and m[1] in code:who.add(code[m[1]])
            elif path.parent.name.startswith('p_'):
                owner=re.fullmatch(r'(?:ON_BATTLE_UI_CARD_ANIM_)?([a-z0-9]+)_(?:s|t|card|upgrade)(?:_?\d+|\b|_).*',sid)
                if owner and owner[1] in code:who.add(code[owner[1]])
    if len(who)==1:
        name=next(iter(who))
        action=next(iter(act)) if len(act)==1 else kind
        if len(skill)==1:action=next(iter(skill))+' · '+action
        return name+' · '+action,'事件关联'
    if len(who)>1:return '共用 · '+kind,'共用'
    if len(act)==1:
        action=next(iter(act))
        return kind+' · '+action,'事件类别'
    return kind,'分类'


def build(bank,root,output,evidence=None):
    paths=sorted(root.glob('hotupdate_*/decoded/character_table_new.decoded.json'))
    data=root/'dmgcalc/data'
    char_file=paths[-1] if paths else data/'character_table.json'
    skill_file=char_file.with_name(char_file.name.replace('character_table','skill_table'))
    chars={k:v['name'] for k,v in read(char_file).items() if v.get('name')}
    for key,(name,_) in EXTRA.items():chars.setdefault(key,name)
    codes=defaultdict(set)
    for k,v in chars.items():
        if k.startswith('char_'):codes[k.split('_')[-1]].add(v)
    code={k:next(iter(v)) for k,v in codes.items() if len(v)==1}
    skills={k:v['levels'][0]['name'] for k,v in read(skill_file).items() if v.get('levels')}
    enemies={}
    enemy_file=data/'enemy_database.json'
    if enemy_file.exists():
        for e in read(enemy_file)['enemies']:
            if e['Value']:
                name=e['Value'][0]['enemyData']['name']['m_value']
                if name:enemies[e['Key']]=name
    raw=next((root/'_audio_pack/04_audio_data').glob('PD_audio_data*.raw'))
    by_name=defaultdict(list)
    for key,sig,row,clip in pairs(raw.read_bytes()):
        by_name[key].append([sig,row,clip])
    if not by_name:raise ValueError('没有可读取的音频事件，检查数据版本')
    voices={}
    if (bank/'语音索引.csv').exists():
        with (bank/'语音索引.csv').open(encoding='utf-8-sig') as f:
            for e in csv.DictReader(f):
                name=chars.get(e['id'],e['operator'])
                voices[e['path']]=(name+' · '+e['type'],e['id'])
    rows=[]
    detail={}
    for path in sorted(bank.rglob('*.wav')):
        rel=path.relative_to(bank).as_posix()
        records=by_name.get(path.stem.lower(),[])
        if rel in voices:
            label,key=voices[rel]
            reason='语音'
            detail[rel]=key
        else:
            label,reason=label_for(path,[r[0] for r in records],chars,code,skills,enemies)
            detail[rel]=records
        rows.append([rel,label,reason])
    # Disambiguate labels without asserting a unique caster of a shared sound.
    from collections import Counter
    totals=Counter(row[1] for row in rows)
    counters=Counter()
    with output.open('x',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(['path','label','source'])
        for rel,label,reason in rows:
            if totals[label]>1 and reason!='语音':
                counters[label]+=1
                label+=f' {counters[label]:02d}'
            w.writerow([rel,label,reason])
    if evidence:
        with evidence.open('x',encoding='utf8') as f:
            json.dump(dict(audio=str(raw),character=str(char_file),enemy=str(enemy_file),skill=str(skill_file),
                           extra=EXTRA,fields=['signal','record_offset','clip_offset'],entries=detail),
                      f,ensure_ascii=False,indent=1)
    print(output,len(rows),dict(Counter(row[2] for row in rows)))


if __name__=='__main__':
    p=argparse.ArgumentParser(description='从本机已导出的游戏表格生成中文音效名称')
    p.add_argument('bank',type=Path)
    p.add_argument('unpack_root',type=Path)
    p.add_argument('--output',type=Path)
    p.add_argument('--evidence',type=Path)
    a=p.parse_args()
    build(a.bank,a.unpack_root,a.output or a.bank/'模板中文名.csv',a.evidence)
