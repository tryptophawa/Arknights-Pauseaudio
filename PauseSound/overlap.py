"""Half-open source intervals. Each connected group shares a reconstruction decision."""


def components(intervals):
    """Sweep the running right edge, including nested and transitive overlaps."""
    group = []
    right = 0
    for lo, hi, item in sorted(intervals, key=lambda r: (r[0], -r[1])):
        if hi <= lo:
            continue
        if group and lo >= right:
            yield start, right, group
            group = []
        if not group:
            start, right = lo, hi
        right = max(right, hi)
        group.append(item)
    if group:
        yield start, right, group


def mark_groups(events, rate=48000):
    intervals = ((e["sample"], round(e["end"] * rate), e)
                 for e in events if e["status"] == "已匹配")
    for key, (start, stop, group) in enumerate(components(intervals), 1):
        for e in group:
            e.update(group=key, group_size=len(group))
