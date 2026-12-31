"""暂停喵音频版。修改这里后重新导出即可。原片剪点和变速在暂停喵里设。
成片以最后一帧为准，超出画面的声音淡出截断。时间均为秒，带 MS 的为毫秒。
不动的原速组沿用原声，只给过轻的事件补足差额。剪切、变速或修改命中组内一声时，
会按原片重叠关系整组重建。最低响度和单声响度可在音频页按 dBFS 设置。
"""
FADE_MS = 4
AUDIO_SHIFT_MS = 0


def choose(event, when):
    """每个已匹配事件调用一次。放在前面的条件优先生效。"""
    # 例 1，某条语音提前 80 毫秒并降低音量。取消下面两行前面的 # 即可尝试。
    # if event['name'].startswith('char_') and when['kept']:
    #     return dict(mode='natural', offset_ms=-80, gain=0.9)
    # 例 2，把第 123 声移到成片的 15.2 秒。
    # if event['id'] == 123:
    #     return dict(mode='natural', at=15.2)
    # 例 3，只在加速片段内让音效也加速，并跟画面一起剪掉暂停。
    # if when['kept'] and when['speed'] > 1:
    #     return dict(mode='timeline')
    if not when.get('in_source', True) or not when.get('in_range', True):
        return dict(mode='drop')
    if not when['kept']:
        # 按原片起音选最近剪点。cut_frame 是原片帧号，seam 是它在成片里的秒数。
        return dict(mode='natural', at=when['seam'])
    # 声音起点跟随画面，声音本身原速播放，允许尾音跨过暂停。
    return dict(mode='natural')


def background(span):
    """只处理主动指定为 timeline 的模板。无需修剪的原声由混音器直接保留。"""
    return dict(mode='tempo', gain=1.0)
