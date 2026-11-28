"""会战报表共用的蓝白表格布局。"""

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from src.request_timing import timed_stage

from ..compat import convert2img
from ..compat.util import pic2b64


_MIDDLE_DOT = "・"
_DOT_FONT_PATH = (
    Path(__file__).resolve().parents[2]
    / "chiffon_bot/shared/render_templates/fonts/SourceHanSansCN-VF.ttf"
)


class _ReportFont:
    def __init__(self, size):
        self._font = convert2img._load_font(size)
        self._uses_misans = getattr(self._font, "path", None) == str(convert2img.MISANS_FONT_PATH)
        self._dot_font = None

    def _runs_with_dot(self, text):
        if self._dot_font is None:
            font = ImageFont.truetype(_DOT_FONT_PATH, self._font.size)
            font.set_variation_by_name("Regular")
            self._dot_font = font
        for index, part in enumerate(text.split(_MIDDLE_DOT)):
            if index:
                yield _MIDDLE_DOT, self._dot_font
            if part:
                yield part, self._font

    def getlength(self, text):
        if self._uses_misans and _MIDDLE_DOT in text:
            return sum(font.getlength(part) for part, font in self._runs_with_dot(text))
        return self._font.getlength(text)

    def draw(self, draw, position, text, *, fill):
        if not self._uses_misans or _MIDDLE_DOT not in text:
            draw.text(position, text, font=self._font, fill=fill)
            return
        x, y = position
        # Use the MiSans baseline for both faces even when their ascents differ.
        baseline = y + self._font.getmetrics()[0]
        for part, font in self._runs_with_dot(text):
            draw.text((x, baseline), part, font=font, anchor="ls", fill=fill)
            x += font.getlength(part)


def _wrapped(value, width, font):
    value = str(value)
    if "\n" not in value and font.getlength(value) <= width:
        return [value]
    result, line = [], ""
    for word in re.findall(r"[A-Za-z0-9]+(?:[.:/–-][A-Za-z0-9]+)*%?|[^A-Za-z0-9]", value):
        if word == "\n" or (line and font.getlength(line + word) > width):
            result.append(line)
            line = ""
        if word == "\n":
            continue
        for char in word:
            if line and font.getlength(line + char) > width:
                result.append(line)
                line = ""
            line += char
    return result + ([line] if line else [""])


def _cell_layout(value, width, fonts):
    available = width - 28
    if isinstance(value, dict) and value.get("type") == "knife":
        lines = _wrapped(value["text"], available, fonts[25])
        detail = _wrapped(value["detail"], available, fonts[18]) if value["detail"] else []
        return dict(type="knife", value=value, lines=lines, detail=detail,
                    height=len(lines) * 32 + (len(detail) * 22 + 2 if detail else 0) + 20)
    if isinstance(value, dict) and value.get("type") == "hp":
        lines = _wrapped(value["label"], available, fonts[23])
        caption = _wrapped(value["caption"], available, fonts[20])
        return dict(type="hp", value=value, lines=lines, caption=caption,
                    height=len(lines) * 33 + len(caption) * 29 + 60)
    if isinstance(value, dict) and value.get("type") == "tags":
        size = 30
        font, x, y, row_height, tags = fonts[size], 0, 0, 0, []
        for item in value["items"]:
            lines = _wrapped(item, available - 24, font)
            tag_width = min(available, max(font.getlength(line) for line in lines) + 24)
            tag_height = len(lines) * 38 + 16
            if x and x + tag_width > available:
                x, y, row_height = 0, y + row_height + 10, 0
            tags.append((x, y, tag_width, tag_height, lines))
            x += tag_width + 10
            row_height = max(row_height, tag_height)
        return dict(type="tags", value=value, tags=tags, size=size, height=y + row_height + 30)
    lines = _wrapped(value, available, fonts[23])
    return dict(type="text", lines=lines, height=len(lines) * 33 + 30)


def _draw_cell(draw, cell, x, y, width, height, fonts, centered=False):
    top = y + (height - cell["height"]) / 2 + 15 if centered else y + 15
    x += 14
    if cell["type"] == "knife":
        color, background = cell["value"]["color"], cell["value"]["background"]
        top = y + (height - cell["height"]) / 2 + 10
        available = width - 28
        if background:
            draw.rounded_rectangle((x, top - 2, x + available, top + len(cell["lines"]) * 32),
                                   radius=8, fill=background)
        for index, line in enumerate(cell["lines"]):
            fonts[25].draw(draw, (x + (available - fonts[25].getlength(line)) / 2, top + index * 32 - 1),
                           line, fill=color)
        detail_y = top + len(cell["lines"]) * 32 + 2
        for index, line in enumerate(cell["detail"]):
            fonts[18].draw(draw, (x + (available - fonts[18].getlength(line)) / 2, detail_y + index * 22),
                           line, fill="#53647B")
        return
    if cell["type"] == "tags":
        value = cell["value"]
        color = value["color"]
        for tx, ty, tw, th, lines in cell["tags"]:
            draw.rounded_rectangle((x + tx, top + ty, x + tx + tw, top + ty + th), radius=9,
                                   fill=color if value.get("filled") else "#F5F8FC", outline=color, width=2)
            for index, line in enumerate(lines):
                fonts[cell["size"]].draw(draw, (x + tx + 12, top + ty + 5 + index * 38), line,
                                        fill="white" if value.get("filled") else color)
        return
    for index, line in enumerate(cell["lines"]):
        fonts[23].draw(draw, (x, top + index * 33), line, fill="#172B4D")
    if cell["type"] == "hp":
        value = cell["value"]
        bar_y, bar_width = top + len(cell["lines"]) * 33 + 3, width - 28
        draw.rounded_rectangle((x, bar_y, x + bar_width, bar_y + 17), radius=8, fill="#DEE4EE")
        ratio = max(0, min(1, value["ratio"]))
        if ratio:
            draw.rounded_rectangle((x, bar_y, x + max(3, bar_width * ratio), bar_y + 17), radius=8, fill=value["color"])
        for index, line in enumerate(cell["caption"]):
            fonts[20].draw(draw, (x, bar_y + 26 + index * 29), line, fill="#53647B")


def _report_canvas(title, metadata, cards, sections, note):
    width, ink, muted, blue = 1440, "#172B4D", "#53647B", "#245BBA"
    fonts = {size: _ReportFont(size) for size in (18, 20, 21, 22, 23, 25, 30, 34, 38)}
    layouts = []
    content_y = 280 if cards else 156
    height = content_y
    for label, columns, rows, widths in sections:
        headings = [_wrapped(value, w - 28, fonts[20]) for value, w in zip(columns, widths)]
        header_height = max(len(value) for value in headings) * 29 + 24
        cells = [[_cell_layout(value, w, fonts) for value, w in zip(row, widths)] for row in rows]
        row_heights = [max(value["height"] for value in row) for row in cells]
        layouts.append((label, headings, header_height, cells, row_heights, widths))
        height += (64 if label else 0) + header_height + sum(row_heights) + 26
    note = _wrapped(note, width - 110, fonts[22]) if note else []
    height += len(note) * 33 + 32
    canvas = Image.new("RGB", (width, height), "#F5F6F9")
    draw = ImageDraw.Draw(canvas)

    def text(x, y, value, size=23, color=ink):
        fonts[size].draw(draw, (x, y), str(value), fill=color)

    draw.rectangle((0, 0, width, 130), fill=ink)
    text(40, 26, title, 38, "#FFFFFF")
    text(40, 88, metadata, 25, "#D8E3F8")
    step = (width - 80) // len(cards) if cards else 0
    for index, (number, label) in enumerate(cards):
        x = 40 + index * step
        draw.rounded_rectangle((x, 154, x + step - 14, 254), radius=14, fill="#FFFFFF")
        text(x + 20, 166, number, 34, blue)
        text(x + 20, 215, label, 21, muted)
    y = content_y
    for label, headings, header_height, cells, row_heights, widths in layouts:
        if label:
            draw.rounded_rectangle((40, y, width - 40, y + 52), radius=10, fill=ink)
            text(58, y + 11, label, 25, "#FFFFFF")
            y += 64
        draw.rounded_rectangle((40, y, width - 40, y + header_height), radius=9, fill="#E5EBF6")
        x = 40
        for heading, w in zip(headings, widths):
            for index, line in enumerate(heading):
                text(x + 14, y + 12 + 29 * index, line, 20, blue)
            x += w
        y += header_height
        for row_index, (row, row_height) in enumerate(zip(cells, row_heights)):
            draw.rectangle((40, y, width - 40, y + row_height), fill="#FFFFFF" if row_index % 2 == 0 else "#EEF1F7")
            x = 40
            centered = any(cell["type"] in ("tags", "knife") for cell in row)
            for cell, w in zip(row, widths):
                _draw_cell(draw, cell, x, y, w, row_height, fonts, centered)
                x += w
            y += row_height
        y += 26
    for line in note:
        text(44, y, line, 22, muted)
        y += 33
    return canvas


def _report_image(title, metadata, cards, sections, note):
    with timed_stage("render_canvas"):
        canvas = _report_canvas(title, metadata, cards, sections, note)
    with timed_stage("render_encode"):
        return f"[CQ:image,file={pic2b64(canvas)}]"


def _range_columns_image(title, metadata, caption, columns, note):
    fonts = {size: _ReportFont(size) for size in (20, 22, 23, 25)}
    colors = ("#245BBA", "#3E6EA5", "#536E90", "#667386")
    layouts, bottom = [], 0
    for column in columns:
        cards, height = [], 276
        for group in column["groups"]:
            count = f"{group['count']}人"
            badge = fonts[20].getlength(count) + 16
            heading = _wrapped(group["range"], 228 - badge - 12, fonts[22])
            members = []
            for member, samples in group["members"]:
                sample = f"（{samples}）"
                lines = _wrapped(member, 218 - fonts[20].getlength(sample), fonts[23])
                members.append((lines, sample))
            card_height = 16 + len(heading) * 31 + 14 + sum(len(lines) * 32 + 5 for lines, _ in members) + 12
            cards.append((heading, count, badge, members, card_height))
            height += card_height + 14
        bottom = max(bottom, height if cards else 358)
        layouts.append(cards)
    notes = _wrapped(note, 1360, fonts[20])
    canvas = Image.new("RGB", (1440, bottom + 24 + len(notes) * 28 + 24), "#F5F6F9")
    header = _report_canvas(title, metadata, [], [], "")
    canvas.paste(header.crop((0, 0, 1440, 130)), (0, 0))
    draw = ImageDraw.Draw(canvas)
    fonts[23].draw(draw, (40, 151), caption, fill="#53647B")
    for index, (column, cards) in enumerate(zip(columns, layouts)):
        x, y = 40 + index * 275, 276
        draw.rounded_rectangle((x, 190, x + 260, 262), radius=12, fill="#E5EBF6")
        fonts[25].draw(draw, (x + 16, 198), column["title"], fill="#245BBA")
        fonts[20].draw(draw, (x + 16, 233), column["subtitle"], fill="#53647B")
        if not cards:
            draw.rounded_rectangle((x, y, x + 260, y + 68), radius=12, fill="white")
            fonts[23].draw(draw, (x + 16, y + 20), "暂无样本", fill="#667386")
        for group_index, (heading, count, badge, members, height) in enumerate(cards):
            color = colors[group_index]
            draw.rounded_rectangle((x, y, x + 260, y + height), radius=12, fill="white", outline="#DCE5F2")
            draw.rounded_rectangle((x, y + 12, x + 4, y + height - 12), radius=2, fill=color)
            for line_index, line in enumerate(heading):
                fonts[22].draw(draw, (x + 16, y + 14 + line_index * 31), line, fill=color)
            draw.rounded_rectangle((x + 244 - badge, y + 14, x + 244, y + 42), radius=7, fill="#EEF3FB")
            fonts[20].draw(draw, (x + 252 - badge, y + 13), count, fill=color)
            line_y = y + 16 + len(heading) * 31 + 14
            for lines, sample in members:
                fonts[20].draw(draw, (x + 244 - fonts[20].getlength(sample), line_y + 2), sample,
                               fill="#667386")
                for line in lines:
                    fonts[23].draw(draw, (x + 16, line_y), line, fill="#172B4D")
                    line_y += 32
                line_y += 5
            y += height + 14
    for index, line in enumerate(notes):
        fonts[20].draw(draw, (40, bottom + 24 + index * 28), line, fill="#53647B")
    return f"[CQ:image,file={pic2b64(canvas)}]"


def _chart_report_image(title, metadata, cards, label, chart, note):
    header = _report_canvas(title, metadata, cards, [], "")
    font = _ReportFont(22)
    notes = _wrapped(note, 1330, font)
    y = 344 + chart.height + 20
    canvas = Image.new("RGB", (1440, y + len(notes) * 33 + 24), "#F5F6F9")
    canvas.paste(header.crop((0, 0, 1440, 280)), (0, 0))
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((40, 280, 1400, 332), radius=10, fill="#172B4D")
    _ReportFont(25).draw(draw, (58, 291), label, fill="white")
    canvas.paste(chart, (40, 344))
    for line in notes:
        font.draw(draw, (44, y), line, fill="#53647B")
        y += 33
    return f"[CQ:image,file={pic2b64(canvas)}]"
