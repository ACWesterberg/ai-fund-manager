"""Geometry for the charts of the redesigned pages.

The template draws an SVG stretched over a 100 × 100 box and sets every piece of
text as HTML placed by percentages, so labels keep their size at any width. This
module only works out positions; it knows nothing about the fund.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

TABLE_ROWS = 30


def nice_step(span: float, target: int = 3) -> float:
    """A 1 / 2 / 5 step giving about `target` intervals over `span`."""
    if span <= 0:
        return 1.0
    raw = span / target
    power = 10.0 ** math.floor(math.log10(raw))
    for factor in (1, 2, 5, 10):
        if factor * power >= raw:
            return factor * power
    return 10 * power


def _grid(low: float, high: float) -> list[float]:
    """Gridline values covering low to high, on whole steps."""
    step = nice_step((high - low) or 1.0)
    bottom = math.floor(low / step + 1e-9) * step
    top = math.ceil(high / step - 1e-9) * step
    if top == bottom:
        top = bottom + step
    return [bottom + i * step for i in range(round((top - bottom) / step) + 1)]


def _tick(value: float) -> str:
    """A percent gridline: '+5 %', '0 %', '−2.5 %'."""
    shown = f"{abs(value):.6g}"
    return "0 %" if float(shown) < 1e-9 else f"{'+' if value > 0 else '−'}{shown} %"


def day_label(day: date) -> str:
    return f"{day.day} {day:%b}"


def _axis_dates(days: Sequence[date]) -> list[dict]:
    first, last = days[0], days[-1]
    if first == last:
        return [{"label": day_label(last), "at": "end"}]
    middle = date.fromordinal((first.toordinal() + last.toordinal()) // 2)
    labels = [{"label": day_label(first), "at": "start"}]
    if (last - first).days >= 4:
        labels.append({"label": day_label(middle), "at": "middle"})
    labels.append({"label": day_label(last), "at": "end"})
    return labels


def line_chart(points: Sequence[tuple[str, float]], fmt: Callable[[float], str], *,
               label: str, value_label: str, percent_grid: bool = False,
               lines: Sequence[tuple[str, float]] = (), keep_lines: bool = False,
               pad: float = 0.08) -> dict | None:
    """Positions for one series. None when there are fewer than two points.

    `percent_grid` draws labelled gridlines with a solid zero. `lines` are plan
    levels drawn dashed; one further than 60 % of the plotted range from the
    prices is returned in `off_chart` instead, because fitting it would flatten
    the series into a line that says nothing. `keep_lines` draws them all anyway,
    for the plan editor, where a line that is not there cannot be moved. `pad` is the
    empty room above and below, as a share of the range.
    """
    if len(points) < 2:
        return None
    days = [date.fromisoformat(d[:10]) for d, _ in points]
    values = [float(v) for _, v in points]
    low, high = min(values), max(values)
    span = (high - low) or abs(high) * 0.02 or 1.0

    shown, off_chart = [], []
    for name, level in lines:
        near = keep_lines or low - 0.6 * span <= level <= high + 0.6 * span
        (shown if near else off_chart).append((name, float(level)))
    if shown:
        low = min(low, *(level for _, level in shown))
        high = max(high, *(level for _, level in shown))

    grid: list[float] = []
    if percent_grid:
        low, high = min(low, 0.0), max(high, 0.0)
        grid = _grid(low, high)
        low, high = grid[0], grid[-1]
    room = (high - low or 1.0) * pad
    low, high = low - room, high + room

    first, width = days[0].toordinal(), max(days[-1].toordinal() - days[0].toordinal(), 1)

    def x(day: date) -> float:
        return round(100 * (day.toordinal() - first) / width, 2)

    def y(value: float) -> float:
        return round(100 * (high - value) / (high - low), 2)

    placed = [(x(d), y(v)) for d, v in zip(days, values)]
    path = "M" + " L".join(f"{px} {py}" for px, py in placed)
    every = max(1, math.ceil(len(points) / TABLE_ROWS))
    sampled = [i for i in range(len(points)) if i % every == 0 or i == len(points) - 1]
    return {
        "label": label,
        "value_label": value_label,
        "path": path,
        "area": f"{path} L{placed[-1][0]} 100 L{placed[0][0]} 100 Z",
        "grid": [{"y": y(g), "label": fmt(g), "zero": abs(g) < 1e-9} for g in grid],
        "low": low, "high": high,
        "lines": [{"y": y(level), "label": f"{name} {fmt(level)}", "name": name, "level": level}
                  for name, level in shown],
        "off_chart": [f"{name} {fmt(level)}" for name, level in off_chart],
        "end": {"x": placed[-1][0], "y": placed[-1][1]},
        "axis": _axis_dates(days),
        "points": [[px, py, day_label(d), fmt(v)]
                   for (px, py), d, v in zip(placed, days, values)],
        "table": [(day_label(days[i]), fmt(values[i])) for i in sampled],
    }


@dataclass
class Series:
    """One line of a comparison. `kind` is its look: main (the subject), solid or dashed."""
    name: str
    kind: str
    points: Sequence[tuple[str, float]]

    def at(self, day: str) -> float | None:
        """The last value on or before `day`."""
        return next((v for d, v in reversed(self.points) if d <= day), None)


def spread(wanted: Sequence[float], gap: float, low: float = 0.0, high: float = 100.0) -> list[float]:
    """Move label positions apart until none is closer than `gap`, as little as possible."""
    order = sorted(range(len(wanted)), key=lambda i: wanted[i])
    placed: list[float] = []
    for i in order:
        placed.append(max(wanted[i], low, placed[-1] + gap if placed else low))
    limit = high
    for n in range(len(placed) - 1, -1, -1):
        placed[n] = min(placed[n], limit)
        limit = placed[n] - gap
    out = [0.0] * len(wanted)
    for i, y in zip(order, placed):
        out[i] = round(y, 2)
    return out


def compare_chart(series: Sequence[Series], fmt: Callable[[float], str], *, label: str,
                  label_gap: float = 11.0) -> dict | None:
    """Several series on one percent scale, the first being the subject. None when the
    subject has fewer than two points. The hover reads every series on the days the
    subject has a value, so the figures in one line always belong to the same day."""
    if not series or len(series[0].points) < 2:
        return None
    subject, drawn = series[0], [s for s in series if len(s.points) >= 2]
    days = sorted({d for s in drawn for d, _ in s.points})
    values = [v for s in drawn for _, v in s.points]
    grid = _grid(min(*values, 0.0), max(*values, 0.0))
    room = (grid[-1] - grid[0]) * 0.04
    low, high = grid[0] - room, grid[-1] + room
    first = date.fromisoformat(days[0]).toordinal()
    width = max(date.fromisoformat(days[-1]).toordinal() - first, 1)

    def x(day: str) -> float:
        return round(100 * (date.fromisoformat(day).toordinal() - first) / width, 2)

    def y(value: float) -> float:
        return round(100 * (high - value) / (high - low), 2)

    lines = []
    for s in drawn:
        path = "M" + " L".join(f"{x(d)} {y(v)}" for d, v in s.points)
        end = s.points[-1]
        lines.append({"name": s.name, "kind": s.kind, "path": path, "value": fmt(end[1]),
                      "x": x(end[0]), "y": y(end[1])})
    for line, at in zip(lines, spread([line["y"] for line in lines], label_gap, 4.0, 96.0)):
        line["label_y"] = at
    main = lines[0]
    rows = [(d, [(s.name, s.at(d)) for s in drawn]) for d, _ in subject.points]
    every = max(1, math.ceil(len(rows) / TABLE_ROWS))
    return {
        "label": label, "lines": lines,
        "area": f"{main['path']} L{main['x']} {y(0.0)} L{x(subject.points[0][0])} {y(0.0)} Z",
        "grid": [{"y": y(g), "label": _tick(g), "zero": abs(g) < 1e-9} for g in grid],
        "axis": _axis_dates([date.fromisoformat(d) for d in days]),
        "points": [[x(d), y(dict(row)[subject.name]), day_label(date.fromisoformat(d)),
                    " · ".join(f"{name} {fmt(v)}" for name, v in row if v is not None)]
                   for d, row in rows],
        "names": [s.name for s in drawn],
        "table": [(day_label(date.fromisoformat(d)), ["–" if v is None else fmt(v) for _, v in row])
                  for i, (d, row) in enumerate(rows) if i % every == 0 or i == len(rows) - 1],
    }


def bar_chart(bars: Sequence[tuple[str, float]], fmt: Callable[[float], str], *, label: str,
              value_label: str, labelled: int = 12) -> dict | None:
    """Signed bars from a zero line, in order. None when there is nothing to draw.
    Past `labelled` bars only the last keeps its figure; the rest are in the hover."""
    if not bars:
        return None
    values = [float(v) for _, v in bars]
    low, high = min(*values, 0.0), max(*values, 0.0)
    room = ((high - low) or 1.0) * 0.18          # for the figure outside each bar
    low, high = low - (room if low < 0 else 0), high + (room if high > 0 else 0)
    if high == low:
        high = 1.0

    def y(value: float) -> float:
        return round(100 * (high - value) / (high - low), 2)

    slot = 100 / len(bars)
    return {
        "label": label, "value_label": value_label, "zero": y(0.0),
        "bars": [{"left": round(i * slot, 3), "width": round(slot, 3), "top": min(y(v), y(0.0)),
                  "height": round(abs(y(v) - y(0.0)), 2), "up": v >= 0, "value": fmt(v),
                  "labelled": len(bars) <= labelled or i == len(bars) - 1}
                 for i, v in enumerate(values)],
        "axis": [{"label": bars[0][0]}] + ([{"label": bars[-1][0]}] if len(bars) > 1 else []),
        "points": [[round((i + 0.5) * slot, 2), y(v), name, fmt(v)]
                   for i, (name, v) in enumerate(bars)],
        "table": [(name, fmt(v)) for name, v in bars],
    }
