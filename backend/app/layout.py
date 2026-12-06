"""Turn positioned words/boxes (from PDF text layer or OCR) into layout-preserving text.

Every line is rendered with words placed at a character column proportional to their x
position (like `pdftotext -layout`). Table columns therefore stay aligned, label/value
pairs stay on one line and the rule extractor can reason about columns by char offset.
"""
from statistics import median


def render_lines(items, page_width=None):
    """items: iterable of (x0, y0, x1, y1, text). Returns layout text."""
    items = [i for i in items if i[4] and i[4].strip()]
    if not items:
        return ""
    # character width estimate
    widths = [(x1 - x0) / max(len(t), 1) for x0, y0, x1, y1, t in items]
    cw = max(median(widths), 1e-3)
    heights = [y1 - y0 for x0, y0, x1, y1, t in items]
    lh = max(median(heights), 1e-3)

    # group into lines by vertical centre
    items.sort(key=lambda i: ((i[1] + i[3]) / 2, i[0]))
    lines, cur, cur_y = [], [], None
    for it in items:
        yc = (it[1] + it[3]) / 2
        if cur and abs(yc - cur_y) > lh * 0.55:
            lines.append(cur)
            cur = []
        if not cur:
            cur_y = yc
        cur.append(it)
        cur_y = (cur_y * (len(cur) - 1) + yc) / len(cur)
    if cur:
        lines.append(cur)

    out = []
    for line in lines:
        line.sort(key=lambda i: i[0])
        s = ""
        prev_x1 = None
        for x0, y0, x1, y1, t in line:
            t = t.strip()
            if not s:
                s = " " * int(round(x0 / cw)) + t
            else:
                gap = x0 - prev_x1
                if gap < cw * 1.6:
                    s += " " + t
                else:
                    col = int(round(x0 / cw))
                    s += " " * max(3, col - len(s)) + t
            prev_x1 = x1
        out.append(s.rstrip())
    # drop common left indent
    indent = min((len(l) - len(l.lstrip()) for l in out if l.strip()), default=0)
    return "\n".join(l[indent:] for l in out)
