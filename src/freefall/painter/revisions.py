"""Atomic, reversible edits of normalized drawing commands. No desktop operations."""
from __future__ import annotations

from dataclasses import dataclass
from PIL import ImageChops

from .decompose import PaintingPlan
from .geometry import compact_palette, render_normalized, MAX_EDIT, MAX_ROWS


MAX_INITIAL = 160


@dataclass(frozen=True)
class Draft:
    rows: list
    plan: PaintingPlan
    merged_colors: int

    @classmethod
    def render(cls, rows, *, limit=MAX_ROWS):
        normalized = compact_palette(rows, limit=limit)
        plan = render_normalized(normalized)
        if len(normalized) < 3 or all(lo > 245 for lo, _ in plan.preview.getextrema()):
            raise ValueError("Incomplete or blank draft")
        return cls(normalized, plan, len({row[1].upper() for row in rows}) - len(plan.palette))

    def revise(self, answer: dict) -> Draft:
        action = answer.get('action')
        if action == 'redraw':
            if any(answer.get(k) for k in ('remove', 'replace', 'add')):
                raise ValueError('Mixing edit and redraw')
            return self.render(answer.get('strokes'), limit=MAX_INITIAL)
        if action != 'edit' or answer.get('strokes'):
            raise ValueError('Unknown revision')
        remove, replace, add = (answer.get(k, []) for k in ('remove', 'replace', 'add'))
        if not all(isinstance(chunk, list) for chunk in (remove, replace, add)):
            raise ValueError('Invalid revision')
        if not 1 <= len(remove) + len(replace) + len(add) <= MAX_EDIT:
            raise ValueError('Invalid edit count')
        rows = self.rows.copy()
        touched = set()

        def claim(index):
            if type(index) is not int or not 1 <= index <= len(rows) or index in touched:
                raise ValueError('Invalid or duplicate stroke id')
            touched.add(index)
            return index - 1

        for index in remove:
            rows[claim(index)] = None
        for pair in replace:
            if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[1], list):
                raise ValueError('Invalid replacement')
            rows[claim(pair[0])] = pair[1]
        return self.render([r for r in rows if r is not None] + add)

    def changed_from(self, previous: Draft) -> bool:
        return ImageChops.difference(self.plan.preview, previous.plan.preview).getbbox() is not None

    def manifest(self):
        # ID belongs to the source command, before adjacent segments are joined for Paint.
        return [[i, *row] for i, row in enumerate(self.rows, 1)]
