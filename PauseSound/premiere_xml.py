"""FCP 7 XML interchange for Premiere Pro 23.x and later."""
from fractions import Fraction
from itertools import count
from urllib.parse import quote
from xml.etree import ElementTree as ET

from edit_timeline import SR


# Adobe source in/out coordinates, expressed independently of sequence time.
TICKS_PER_SECOND = 254_016_000_000


def tag(parent, name, value=None, **attributes):
    el = ET.SubElement(parent, name, attributes)
    if value is not None:
        el.text = str(value)
    return el


def file_url(path):
    # Adobe writes drive letters as C%3a, with UTF-8 path components.
    path = path.resolve()
    if path.drive.startswith("\\\\"):
        return path.as_uri()
    return "file://localhost/" + quote(path.as_posix().lstrip("/"), safe="/")


def frame_rate(plan):
    fps = plan["fps"]
    base = round(fps)
    choices = (Fraction(base), Fraction(base * 1000, 1001))
    rate = min(choices, key=lambda r: abs(float(r) - fps))
    if (not 1 <= base <= 240 or abs(float(rate) - fps) > 1e-5 or
            abs(1 / fps - 1 / float(rate)) * max(plan["frames"], plan["output_frames"]) * SR > .5):
        raise ValueError(f"PR XML 无法精确表示 {fps:g} fps，请先转换为标准恒定帧率")
    return rate


class Project:
    def __init__(self, plan):
        self.plan = plan
        self.rate = frame_rate(plan)
        self.ids = count(1)
        self.files = {}
        self.name = "暂停喵 · " + plan["title"]

    def timing(self, parent):
        rate = tag(parent, "rate")
        tag(rate, "timebase", round(self.rate))
        tag(rate, "ntsc", "FALSE" if self.rate.denominator == 1 else "TRUE")

    def characteristics(self, parent, audio=None):
        spec = tag(parent, "samplecharacteristics")
        if audio:
            tag(spec, "depth", audio["depth"])
            tag(spec, "samplerate", audio["rate"])
        else:
            self.timing(spec)
            for key in ("width", "height"):
                tag(spec, key, self.plan["input"][key])
            tag(spec, "anamorphic", "FALSE")
            tag(spec, "pixelaspectratio", "square")
            tag(spec, "fielddominance", "none")

    def media_file(self, parent, clip):
        path = clip["path"]
        if path in self.files:
            tag(parent, "file", id=self.files[path])
            return
        identity = f"file-{len(self.files) + 1}"
        self.files[path] = identity
        file = tag(parent, "file", id=identity)
        tag(file, "name", path.name)
        tag(file, "pathurl", file_url(path))
        self.timing(file)
        tag(file, "duration", clip["duration"])
        media = tag(file, "media")
        if "channels" in clip:
            audio = tag(media, "audio")
            self.characteristics(audio, clip)
            tag(audio, "channelcount", clip["channels"])
        else:
            self.characteristics(tag(media, "video"))

    def item(self, track, clip, identity, channel=0, master=None):
        item = tag(track, "clipitem", id=identity)
        if channel:
            item.set("premiereChannelType", "stereo" if clip["channels"] == 2 else "mono")
        if master:
            tag(item, "masterclipid", master)
        tag(item, "name", clip["name"])
        tag(item, "enabled", "FALSE" if clip.get("disabled") else "TRUE")
        tag(item, "duration", clip["duration"])
        self.timing(item)
        start, end = clip["start"], clip["end"]
        src = clip.get("in", 0)
        for key, value in (("start", start), ("end", end), ("in", src), ("out", src + end - start)):
            tag(item, key, value)
        if not master:
            # Use the same rational clock as the frame fields. A sequence
            # position here would shift trimmed shots and repeated events.
            tag(item, "pproTicksIn", round(src * TICKS_PER_SECOND / self.rate))
            tag(item, "pproTicksOut", round((src + end - start) * TICKS_PER_SECOND / self.rate))
        self.media_file(item, clip)
        if channel:
            source = tag(item, "sourcetrack")
            tag(source, "mediatype", "audio")
            tag(source, "trackindex", channel)
        return item

    def audio_tracks(self, audio, clips, index, master=None):
        # Premiere expands stereo into two related channels in interchange XML.
        channels = clips[0]["channels"]
        tracks = [tag(audio, "track", premiereTrackType="Stereo" if channels == 2 else "Mono",
                      currentExplodedTrackIndex=str(c), totalExplodedTrackCount=str(channels))
                  for c in range(channels)]
        for number, clip in enumerate(clips, 1):
            ids = [f"clipitem-{next(self.ids)}" for _ in tracks]
            for c, track in enumerate(tracks, 1):
                item = self.item(track, clip, ids[c-1], c, master)
                if channels == 2:
                    for i, ref in enumerate(ids, 1):
                        link = tag(item, "link")
                        tag(link, "linkclipref", ref)
                        tag(link, "mediatype", "audio")
                        tag(link, "trackindex", 2 * index + i)
                        tag(link, "clipindex", number)
                        tag(link, "groupindex", 1)
        for c, track in enumerate(tracks, 1):
            tag(track, "enabled", "TRUE")
            tag(track, "locked", "FALSE")
            tag(track, "outputchannelindex", c)

    def asset(self, clip):
        identity = f"masterclip-{next(self.ids)}"
        master = ET.Element("clip", id=identity, explodedTracks="true")
        tag(master, "masterclipid", identity)
        tag(master, "ismasterclip", "TRUE")
        tag(master, "name", clip["name"])
        tag(master, "duration", clip["duration"])
        self.timing(master)
        self.audio_tracks(tag(tag(master, "media"), "audio"), [clip], 0, identity)
        return master

    def sequence(self, picture, tracks):
        seq = ET.Element("sequence", id="sequence-1", explodedTracks="true")
        tag(seq, "name", self.name)
        tag(seq, "duration", self.plan["output_frames"])
        self.timing(seq)
        tc = tag(seq, "timecode")
        self.timing(tc)
        tag(tc, "frame", 0)
        tag(tc, "displayformat", "NDF")
        media = tag(seq, "media")
        video = tag(media, "video")
        self.characteristics(tag(video, "format"))
        track = tag(video, "track")
        for clip in picture:
            self.item(track, clip, f"clipitem-{next(self.ids)}")
        tag(track, "enabled", "TRUE")
        tag(track, "locked", "FALSE")
        audio = tag(media, "audio")
        tag(audio, "numOutputChannels", 2)
        self.characteristics(tag(audio, "format"), dict(depth=32, rate=SR))
        outputs = tag(audio, "outputs")
        for index in (1, 2):
            group = tag(outputs, "group")
            tag(group, "index", index)
            tag(group, "numchannels", 1)
            tag(group, "downmix", 0)
            tag(tag(group, "channel"), "index", index)
        for i, lane in enumerate(tracks):
            self.audio_tracks(audio, lane, i)
        return seq

    def write(self, target, picture, tracks, references, library):
        # Stream the bank so large collections do not require a DOM per template.
        with target.open("xb") as stream:
            def write(node):
                stream.write(ET.tostring(node, encoding="utf-8") + b"\n")

            stream.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n'
                         b'<xmeml version="4"><project>')
            name = ET.Element("name")
            name.text = self.name
            write(name)
            stream.write(b"<children>")
            write(self.sequence(picture, tracks))
            for label, assets in (("原声与试听混音", references), ("音效模板库", library)):
                if assets is None:
                    continue
                stream.write(f"<bin><name>{label}</name><children>".encode("utf8"))
                for clip in assets:
                    write(self.asset(clip))
                stream.write(b"</children></bin>")
            stream.write(b"</children></project></xmeml>\n")
