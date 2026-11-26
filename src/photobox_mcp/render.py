"""Aperçu local approximatif des pages (PNG), pour vérifier une mise en page avant de l'enregistrer.

Les photos viennent des vignettes du stockage Photobox ; les textes sont dessinés avec une
police système (le rendu réel utilise la police choisie).
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont

from .albx import P, Album, _unb64json
from .auth import CONFIG_DIR

CACHE = CONFIG_DIR / "thumb-cache"
S3_DEV = "https://s3-eu-west-1.amazonaws.com/albelli-editor-assets-dev/"
CDN = "https://d5zkb61hwypy5.cloudfront.net/"
FONT_CANDIDATES = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                   "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]


def _font(px: int):
    for f in FONT_CANDIDATES:
        if Path(f).exists():
            return ImageFont.truetype(f, max(6, px))
    return ImageFont.load_default()


class Renderer:
    def __init__(self, client, dpi: int = 50):
        self.client = client
        self.dpi = dpi
        self.http = httpx.Client(timeout=60, follow_redirects=True)
        CACHE.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ images
    def _fetch(self, key: str, url: str) -> Image.Image | None:
        path = CACHE / (re.sub(r"[^\w.-]", "_", key)[:120] + ".img")
        if not path.exists():
            try:
                r = self.http.get(url)
                r.raise_for_status()
                path.write_bytes(r.content)
            except Exception:
                return None
        try:
            return Image.open(path).convert("RGBA")
        except Exception:
            return None

    def prefetch_photos(self, ids: list[str]) -> None:
        missing = [i for i in ids if not (CACHE / f"photo_{i}.img").exists()]
        for k in range(0, len(missing), 50):
            for info in self.client.get_uploads(missing[k:k + 50]):
                pid = info.get("uploadId") or info.get("imageId")
                thumbs = sorted(info.get("thumbnails") or [], key=lambda t: t["width"])
                pick = next((t for t in thumbs if t["width"] >= 800), thumbs[-1] if thumbs else None)
                if pick:
                    self._fetch(f"photo_{pid}", pick["url"])

    def photo(self, pid: str) -> Image.Image | None:
        path = CACHE / f"photo_{pid}.img"
        if not path.exists():
            self.prefetch_photos([pid])
        return self._fetch(f"photo_{pid}", "") if path.exists() else None

    # ------------------------------------------------------------ rendu
    def render_page(self, album: Album, index: int) -> Image.Image:
        s = album.surface(index)
        W, H = float(s.get("width")), float(s.get("height"))
        d = self.dpi
        img = Image.new("RGBA", (round(W * d), round(H * d)), "white")
        content = s.find(f"{P}content")
        self.prefetch_photos([ph.get("photoID") for ph in s.iter(f"{P}photoOrganizerPhoto")])
        for el in (content if content is not None else []):
            self._draw_element(img, el)
        draw = ImageDraw.Draw(img)
        if s.get("target") == "spread":
            draw.line([(img.width // 2, 0), (img.width // 2, img.height)], fill=(150, 150, 150, 255), width=1)
        draw.rectangle([0, 0, img.width - 1, img.height - 1], outline=(120, 120, 120, 255))
        return img.convert("RGB")

    def _draw_element(self, canvas: Image.Image, el) -> None:
        d = self.dpi
        w, h = float(el.get("width")), float(el.get("height"))
        x, y = float(el.get("x")), float(el.get("y"))
        rot_el = el.find(f"{P}rotation")
        angle = float(rot_el.get("angle")) if rot_el is not None else 0.0
        pw, ph = max(1, round(w * d)), max(1, round(h * d))
        tile: Image.Image | None = None

        if el.tag == f"{P}colorContainer":
            tile = Image.new("RGBA", (pw, ph), el.get("fillColor") or "#ffffff")
        else:
            photo = el.find(f"{P}photoOrganizerPhoto")
            asset = el.find(f"{P}imageAsset")
            if photo is not None:
                src = self.photo(photo.get("photoID"))
                iw, ih = float(photo.get("width")), float(photo.get("height"))
                ox, oy = float(photo.get("offsetX") or 0), float(photo.get("offsetY") or 0)
                if src is not None and iw > 0 and ih > 0:
                    big = src.resize((max(1, round(iw * d)), max(1, round(ih * d))))
                    tile = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
                    tile.paste(big, (round((pw - big.width) / 2 + ox * d), round((ph - big.height) / 2 + oy * d)))
                else:
                    tile = Image.new("RGBA", (pw, ph), (200, 200, 200, 255))
            elif asset is not None and asset.get("assetType") == "textarea":
                tile = self._text_tile(_unb64json(asset.get("text")), pw, ph)
            elif asset is not None and asset.get("href"):
                href = asset.get("href").replace(S3_DEV, CDN)
                src = self._fetch(f"asset_{asset.get('assetId') or href}", href)
                if src is not None:
                    tile = src.resize((pw, ph))
            else:  # emplacement photo vide
                tile = Image.new("RGBA", (pw, ph), (225, 225, 235, 255))
                ImageDraw.Draw(tile).rectangle([0, 0, pw - 1, ph - 1], outline=(140, 140, 170, 255), width=2)
        if tile is None:
            return
        if angle:
            tile = tile.rotate(-angle, expand=True, resample=Image.BICUBIC)
        canvas.alpha_composite(tile, (round(x * d - tile.width / 2), round(y * d - tile.height / 2)))

    def _text_tile(self, t: dict, pw: int, ph: int) -> Image.Image:
        tile = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        content = t.get("content") or ""
        if not content:
            return tile
        size_pt = float(str(t.get("fontSize", "12pt")).rstrip("pt") or 12)
        font = _font(round(size_pt / 72 * self.dpi))
        draw = ImageDraw.Draw(tile)
        # retour à la ligne simple selon la largeur
        lines: list[str] = []
        for para in content.split("\n"):
            cur = ""
            for word in para.split(" "):
                test = (cur + " " + word).strip()
                if draw.textlength(test, font=font) <= pw or not cur:
                    cur = test
                else:
                    lines.append(cur)
                    cur = word
            lines.append(cur)
        lh = font.size * 1.25
        align = t.get("horizontalAlignment", "center")
        for i, line in enumerate(lines):
            lw = draw.textlength(line, font=font)
            lx = 0 if align == "left" else (pw - lw if align == "right" else (pw - lw) / 2)
            draw.text((lx, i * lh), line, font=font, fill=t.get("color", "#000000"))
        return tile

    def render_pages(self, album: Album, indices: list[int], max_width: int = 1600) -> bytes:
        """Planche PNG de plusieurs pages empilées verticalement, avec leurs numéros."""
        imgs = [(i, self.render_page(album, i)) for i in indices]
        label_h = 22
        width = min(max_width, max(im.width for _, im in imgs))
        scaled = []
        for i, im in imgs:
            if im.width > width:
                im = im.resize((width, round(im.height * width / im.width)))
            scaled.append((i, im))
        total = sum(im.height + label_h + 10 for _, im in scaled)
        sheet = Image.new("RGB", (width, total), (245, 245, 245))
        draw = ImageDraw.Draw(sheet)
        yy = 0
        for i, im in scaled:
            s = album.surface(i)
            draw.text((4, yy + 3), f"page {i} — {s.get('target')} « {s.get('label')} »", fill=(0, 0, 0), font=_font(14))
            sheet.paste(im, (0, yy + label_h))
            yy += im.height + label_h + 10
        buf = io.BytesIO()
        sheet.save(buf, "PNG", optimize=True)
        return buf.getvalue()
