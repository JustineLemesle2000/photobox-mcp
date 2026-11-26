"""Calcul automatique de mises en page (positions en pouces)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Box:
    left: float
    top: float
    width: float
    height: float


def _split_rows(aspects: list[float], rows: int) -> list[list[int]]:
    """Répartit les photos (dans l'ordre) en `rows` lignes de largeurs relatives équilibrées."""
    n = len(aspects)
    total = sum(aspects)
    target = total / rows
    out, cur, acc = [], [], 0.0
    for i, a in enumerate(aspects):
        rows_after = rows - len(out) - 1  # lignes encore à ouvrir après la ligne courante
        if cur and rows_after > 0 and (acc + a / 2 > target or n - i <= rows_after):
            out.append(cur)
            cur, acc = [], 0.0
        cur.append(i)
        acc += a
    out.append(cur)
    while len(out) < rows:  # sécurité
        big = max(range(len(out)), key=lambda k: len(out[k]))
        if len(out[big]) < 2:
            break
        out.insert(big + 1, [out[big].pop()])
    return out


def justified(aspects: list[float], area: Box, gap: float) -> list[Box]:
    """Mise en page « justifiée » sans recadrage : lignes de photos à hauteur égale,
    on choisit le nombre de lignes qui occupe le mieux la zone, puis on centre."""
    n = len(aspects)
    if n == 0:
        return []
    best = None
    for rows in range(1, n + 1):
        groups = _split_rows(aspects, rows)
        # hauteur de chaque ligne si elle remplit la largeur
        heights = [(area.width - gap * (len(g) - 1)) / sum(aspects[i] for i in g) for g in groups]
        total_h = sum(heights) + gap * (len(groups) - 1)
        scale = min(1.0, (area.height - gap * (len(groups) - 1)) / (sum(heights) or 1))
        used = sum(sum(aspects[i] for i in g) * (h * scale) ** 2 for g, h in zip(groups, heights))
        if best is None or used > best[0]:
            best = (used, groups, heights, scale, total_h)
    _, groups, heights, scale, _ = best
    heights = [h * scale for h in heights]
    total_h = sum(heights) + gap * (len(groups) - 1)
    y = area.top + (area.height - total_h) / 2
    boxes: list[Box | None] = [None] * n
    for g, h in zip(groups, heights):
        row_w = sum(aspects[i] * h for i in g) + gap * (len(g) - 1)
        x = area.left + (area.width - row_w) / 2
        for i in g:
            w = aspects[i] * h
            boxes[i] = Box(x, y, w, h)
            x += w + gap
        y += h + gap
    return boxes  # type: ignore[return-value]


def grid(n: int, area: Box, gap: float, cols: int | None = None) -> list[Box]:
    """Grille régulière (les photos sont recadrées pour remplir chaque case)."""
    if n == 0:
        return []
    if cols is None:
        import math
        best = None
        for c in range(1, n + 1):
            r = math.ceil(n / c)
            cw = (area.width - gap * (c - 1)) / c
            ch = (area.height - gap * (r - 1)) / r
            score = -abs(cw / ch - 1.25)  # cases légèrement paysage
            if best is None or score > best[0]:
                best = (score, c)
        cols = best[1]
    import math
    rows = math.ceil(n / cols)
    cw = (area.width - gap * (cols - 1)) / cols
    ch = (area.height - gap * (rows - 1)) / rows
    out = []
    for k in range(n):
        r, c = divmod(k, cols)
        in_row = min(cols, n - r * cols)
        offset = (area.width - (in_row * cw + gap * (in_row - 1))) / 2  # centre la dernière ligne
        out.append(Box(area.left + offset + c * (cw + gap), area.top + r * (ch + gap), cw, ch))
    return out


def page_area(surface_width: float, surface_height: float, target: str, side: str, margin: float) -> Box:
    """Zone utile : `side` = left | right | both (double page entière) | page."""
    if target == "spread" and side in ("left", "right"):
        half = surface_width / 2
        left = 0 if side == "left" else half
        return Box(left + margin, margin, half - 2 * margin, surface_height - 2 * margin)
    return Box(margin, margin, surface_width - 2 * margin, surface_height - 2 * margin)
