"""供你改动的规则。保存后重新导出，原片和上次的结果不动。所有时间均为秒。"""

# 均用剪辑前的画面时间，左闭右开。界面里也能填写变速段。
SPEEDS = []     # 例如 [(30, 36, 1.5), (72, 76, 0.5)]，分别加速和慢放
KEEP = []       # 例如 [(12.2, 12.7)]，自动暂停检测器不能剪这里
CUTS = []       # 例如 [(80, 82)]，无论自动识别如何都剪掉
FADE_MS = 4     # 切口的原声余音短淡入淡出，不改变时长
AUDIO_SHIFT_MS = 0  # 额外音画校正，正数让音频整体晚到
KEEP_TAILS = True   # 尾音超出画面时定格最后一帧，直到声音播完

def choose(event, when):
    """为每一声选处理方法，返回字典。示例见 docs/改音频规则.md。"""
    # 在下面插入自己的条件，例如一条语音提前 80 毫秒，音量变为 90%。
    # if event['name'].startswith('char_') and when['kept']:
    #     return dict(mode='natural', offset_ms=-80, gain=0.9)
    # if event['id'] == 123:
    #     return dict(mode='natural', at=15.2)  # 成片 15.2 秒响起
    # 音画偏移可能让起点落在原片画面之外，这种情况不算暂停。
    if not when.get('in_source', True) or not when.get('in_range', True):
        return dict(mode='drop')
    # 所有已匹配模板都按起点判断，包括暂停键音效和环境声。
    if not when['kept']:
        # 先按原片时间找最近的剪点，再映射到成片。
        return dict(mode='natural', at=when['seam'])
    # 暂停前已开始的声音保留原起点和完整尾音，跨过切口也不中断。
    return dict(mode='natural')

def background(span):
    """只处理指定为 timeline 的模板，原声残差不会混回。"""
    # tempo 保持音高，rate 变速时连音高一起变化，mute 静音。
    return dict(mode='tempo', gain=1.0)
