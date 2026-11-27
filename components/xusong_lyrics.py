"""Daily selection from a locally editable collection of lyrics."""
import datetime
import json

from PIL import Image, ImageDraw

from .common import BLACK, WHITE, ROOT, font

PATH = ROOT / 'xusong_lyrics.json'


def fetch(cfg):
    entries = json.loads(PATH.read_text(encoding='utf-8-sig'))
    if not isinstance(entries, list) or not entries:
        raise ValueError('xusong_lyrics.json 必须包含至少一条歌词')
    for entry in entries:
        if not isinstance(entry, dict) or any(not isinstance(entry.get(k), str) or not entry[k].strip()
                                              for k in ('song', 'lyrics')):
            raise ValueError('每条歌词都需要非空的 song 和 lyrics 字符串')
    return entries[datetime.date.today().toordinal() % len(entries)]


def preview_data():
    return {'song': '歌曲名称', 'lyrics': '在配置文件中\n写下喜欢的歌词'}


def wrap(draw, text, face, width):
    lines = []
    for paragraph in text.splitlines():
        line = ''
        for char in paragraph:
            if line and draw.textlength(line + char, font=face) > width:
                lines.append(line)
                line = ''
            line += char
        lines.append(line)
    return lines


def draw(data, cfg):
    im = Image.new('RGB', (200, 141), WHITE)
    d = ImageDraw.Draw(im)
    if not data:
        d.text((10, 48), '歌词读取失败', font=font(16), fill=BLACK)
        return im
    for size in range(19, 11, -1):
        face = font(size)
        lines = wrap(d, data['lyrics'], face, 178)
        spacing = size + 5
        if len(lines) * spacing <= 94:
            break
    limit = 94 // spacing
    if len(lines) > limit:
        lines = lines[:limit]
        while lines[-1] and d.textlength(lines[-1] + '…', font=face) > 178:
            lines[-1] = lines[-1][:-1]
        lines[-1] += '…'
    y = 8 + max(0, (94 - len(lines) * spacing) // 2)
    for line in lines:
        d.text((10, y), line, font=face, fill=BLACK)
        y += spacing
    d.line((10, 108, 189, 108), fill=BLACK)
    song = '— ' + data['song']
    small = font(14)
    while song and d.textlength(song, font=small) > 178:
        song = song[:-1]
    if song != '— ' + data['song']:
        while song and d.textlength(song + '…', font=small) > 178:
            song = song[:-1]
        song += '…'
    d.text((190 - d.textlength(song, font=small), 115), song, font=small, fill=BLACK)
    return im


COMPONENT = {'id': 'xusong_lyrics', 'label': '许嵩歌词', 'size': 'quarter',
             'fetch': fetch, 'draw': draw, 'preview_data': preview_data}
