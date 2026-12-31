"""Geometry for the one-series line charts of the redesigned pages.

The template draws an SVG stretched over a 100 × 100 box and sets every piece of
text as HTML placed by percentages, so labels keep their size at any width. This
module only works out positions; it knows nothing about the fund.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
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
        step = nice_step((high - low) or 1.0)
        bottom = math.floor(low / step + 1e-9) * step
        top = math.ceil(high / step - 1e-9) * step
        if top == bottom:
            top = bottom + step
        grid = [bottom + i * step for i in range(round((top - bottom) / step) + 1)]
        low, high = bottom, top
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
