"""Sidecars are published using a hard link (atomic, no replacement)."""
import os
import re
import secrets
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,42,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def stamp(cs):
    return f"{cs//360000}:{cs//6000%60:02}:{cs//100%60:02}.{cs%100:02}"


def render(comments, fmt, seconds):
    root, lines = ET.Element("i"), [HEADER]
    for i, comment in enumerate(comments):
        time, mode, color, *_ = comment["p"].split(",")
        start, mode, color = int(Decimal(time)*100), int(mode), int(color)
        if not 0 <= start < seconds*100 or not 0 <= color <= 0xffffff or Decimal(time) < 0:
            raise ValueError("弹幕时间或颜色越界")
        text = re.sub(r"[\x00-\x1f]", " ", comment["m"])
        if fmt == "xml":
            ET.SubElement(root, "d", p=f"{time},{mode},25,{color},0,0,0,{i}").text = text
        else:
            text = text.translate(str.maketrans({"\\": "＼", "{": "｛", "}": "｝"}))
            bgr = color.to_bytes(3, "little").hex()
            y = 50 + 50*(i % 16)
            pos = f"pos(960,{1030-y if mode == 4 else y})" if mode in (4, 5) else f"move(2000,{y},-800,{y})"
            end = min(start+600, int(seconds*100))
            lines.append(f"Dialogue: 0,{stamp(start)},{stamp(end)},Default,,0,0,0,,{{\\{pos}\\c&H{bgr}&}}{text}\n")
    if not comments:
        raise ValueError("无弹幕")
    if fmt == "xml":
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        ET.fromstring(data)
        return data
    return "".join(lines).encode()


def mapped(config, path, fmt):
    root = Path(os.getenv("DANMU_EXPORT_ROOT", ""))
    prefix, directory, video = map(Path, (config.prefix, config.directory, path))
    if fmt not in ("xml", "ass") or root == Path("/") or any(
            not p.is_absolute() or ".." in p.parts for p in (root, prefix, directory, video)):
        raise ValueError("映射无效")
    target = (directory / video.relative_to(prefix)).with_suffix("." + fmt)
    target.relative_to(root)
    if target.parent.resolve(strict=True) != target.parent or target.is_symlink():
        raise ValueError("不允许符号链接")
    return target


def publish(target, data):
    fd = os.open("/", os.O_DIRECTORY)
    tmp = ".danmu-" + secrets.token_hex(16)
    try:
        for part in target.parent.parts[1:]:
            child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        handle = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o644, dir_fd=fd)
        try:
            with os.fdopen(handle, "w+b") as stream:
                stream.write(data)
                stream.seek(0)
                if stream.read() != data:
                    raise OSError("校验失败")
            os.link(tmp, target.name, src_dir_fd=fd, dst_dir_fd=fd)
            return "已导出"
        except FileExistsError:
            return "已有文件，跳过"
        finally:
            os.unlink(tmp, dir_fd=fd)
    finally:
        os.close(fd)
