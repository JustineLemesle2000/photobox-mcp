"""Lecture / modification du format ALBX (XML des projets de l'éditeur Photobox).

Conventions observées dans les vrais projets :
- unités en pouces ; origine en haut à gauche de la zone finie (hors fond perdu) ;
- `x`, `y` d'un imageContainer = CENTRE du cadre ;
- printSurface : cover / page (1re et dernière) / spread (double page) ;
- photo : <photoOrganizerPhoto photoID=<id d'upload> width/height=taille affichée (remplissage)>
- texte : imageAsset xsi:type="editor:textArea" + JSON base64 + document Cimpress (deflate+base64).
"""

from __future__ import annotations

import base64
import copy
import json
import re
import urllib.parse
import zlib
import xml.etree.ElementTree as ET

NS_P = "urn:albumprinter.com:product:2.0"
NS_E = "urn:albumprinter.com:product:editor:4.0"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"
ET.register_namespace("", NS_P)
ET.register_namespace("editor", NS_E)
ET.register_namespace("xsi", NS_XSI)

P = f"{{{NS_P}}}"
E = f"{{{NS_E}}}"
XSI_TYPE = f"{{{NS_XSI}}}type"

FONT_REPO = "https://fonts.documents.cimpress.io/v1/repositories/1a0b1afe-08c0-4196-9cc3-03bf27187f0c/published"
TEXT_RENDER_HREF = "https://rendering.documents.cimpress.io/v1/ap/preview?format=png&pixel=0.0033333333333333335in"

ENHANCE_PAYLOAD = base64.b64encode(b'{"Effects":[{"Type":"Enhance","Strength":0}]}').decode()


def _f(v: float) -> str:
    return f"{v:.4f}"


def _b64json(d: dict) -> str:
    return base64.b64encode(json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode()).decode()


def _unb64json(s: str) -> dict:
    return json.loads(base64.b64decode(s).decode())


class Album:
    def __init__(self, xml_text: str):
        xml_text = xml_text.lstrip("﻿")
        self.root = ET.fromstring(xml_text.encode("utf-8"))
        self.surfaces_el = self.root.find(f"{P}printSurfaces")
        if self.surfaces_el is None:
            raise ValueError("ALBX invalide : pas de <printSurfaces>")

    # ------------------------------------------------------------ sérialisation
    def to_xml(self) -> str:
        self._sync_meta()
        body = ET.tostring(self.root, encoding="unicode", short_empty_elements=True)
        return '<?xml version="1.0" encoding="utf-8"?>' + body

    def _sync_meta(self) -> None:
        # layoutSpacings doit avoir une entrée par printSurface
        n = len(self.surfaces)
        tag = self._meta_tag("layoutSpacings")
        if tag is not None:
            try:
                arr = json.loads(base64.b64decode(tag.get("value")))
            except Exception:
                arr = []
            default = arr[0] if arr else {"outer": 0, "inner": 0}
            arr = (arr + [default] * n)[:n]
            tag.set("value", base64.b64encode(json.dumps(arr, separators=(",", ":")).encode()).decode())
        # storedPhotos = toutes les photos utilisées (+ celles déjà présentes)
        stored = self.root.find(f"{E}storedPhotos")
        if stored is None:
            stored = ET.SubElement(self.root, f"{E}storedPhotos")
        have = {e.get("id") for e in stored}
        for pid in self.used_photo_ids():
            if pid not in have:
                ET.SubElement(stored, f"{E}organizePhoto", {"id": pid})
                have.add(pid)

    def _meta_tag(self, name: str):
        meta = self.root.find(f"{P}meta")
        if meta is None:
            return None
        for t in meta.findall(f"{P}tag"):
            if t.get("name") == name:
                return t
        return None

    # ---------------------------------------------------------------- lecture
    @property
    def surfaces(self) -> list[ET.Element]:
        return self.surfaces_el.findall(f"{P}printSurface")

    @property
    def article_id(self) -> str:
        return self.root.get("articleId")

    def surface(self, index: int) -> ET.Element:
        s = self.surfaces
        if not 0 <= index < len(s):
            raise IndexError(f"Page {index} inexistante (0..{len(s) - 1})")
        return s[index]

    def used_photo_ids(self) -> list[str]:
        out = []
        for ph in self.surfaces_el.iter(f"{P}photoOrganizerPhoto"):
            pid = ph.get("photoID")
            if pid and pid not in out:
                out.append(pid)
        return out

    def stored_photo_ids(self) -> list[str]:
        stored = self.root.find(f"{E}storedPhotos")
        return [e.get("id") for e in stored] if stored is not None else []

    @staticmethod
    def _content(surface: ET.Element) -> ET.Element:
        c = surface.find(f"{P}content")
        if c is None:
            c = ET.SubElement(surface, f"{P}content")
        return c

    def elements(self, index: int) -> list[dict]:
        """Décrit les éléments d'une page (index = position dans <content>)."""
        out = []
        for i, el in enumerate(self._content(self.surface(index))):
            out.append(self._describe(i, el))
        return out

    def _describe(self, i: int, el: ET.Element) -> dict:
        w, h = float(el.get("width")), float(el.get("height"))
        x, y = float(el.get("x")), float(el.get("y"))
        rot = el.find(f"{P}rotation")
        d = {
            "element": i,
            "box": {"left": round(x - w / 2, 3), "top": round(y - h / 2, 3), "width": round(w, 3), "height": round(h, 3)},
            "rotation": float(rot.get("angle")) if rot is not None else 0.0,
        }
        if el.get("restriction") == "background":
            d["background"] = True
        if el.tag == f"{P}colorContainer":
            d["kind"] = "color"
            d["color"] = el.get("fillColor")
            return d
        photo = el.find(f"{P}photoOrganizerPhoto")
        asset = el.find(f"{P}imageAsset")
        if photo is not None:
            d["kind"] = "photo"
            d["photoId"] = photo.get("photoID")
        elif asset is not None and asset.get("assetType") == "textarea":
            t = _unb64json(asset.get("text"))
            d["kind"] = "text"
            d.update({k: t.get(k) for k in ("content", "fontSrc", "fontSize", "color", "horizontalAlignment", "bold", "italic")})
        elif asset is not None:
            d["kind"] = asset.get("assetType") or "asset"
            d["assetId"] = asset.get("assetId")
        else:
            d["kind"] = "empty_photo_slot"
        return d

    def summary(self) -> dict:
        pages = []
        for i, s in enumerate(self.surfaces):
            pages.append({
                "page": i,
                "label": s.get("label"),
                "type": s.get("target"),
                "width": float(s.get("width")),
                "height": float(s.get("height")),
                "elements": self.elements(i),
            })
        return {"articleId": self.article_id, "unit": "inch", "pages": pages}

    # --------------------------------------------------------- modifications
    def clear_page(self, index: int, keep_background: bool = True) -> None:
        c = self._content(self.surface(index))
        for el in list(c):
            if keep_background and el.get("restriction") == "background":
                continue
            c.remove(el)

    def remove_element(self, index: int, element: int) -> None:
        c = self._content(self.surface(index))
        c.remove(list(c)[element])

    def move_element(self, index: int, element: int, left: float | None = None, top: float | None = None,
                     width: float | None = None, height: float | None = None,
                     rotation: float | None = None) -> None:
        el = list(self._content(self.surface(index)))[element]
        w = float(el.get("width")) if width is None else width
        h = float(el.get("height")) if height is None else height
        l = float(el.get("x")) - float(el.get("width")) / 2 if left is None else left
        t = float(el.get("y")) - float(el.get("height")) / 2 if top is None else top
        self._set_box(el, l, t, w, h)
        if rotation is not None:
            el.find(f"{P}rotation").set("angle", _f(rotation).rstrip("0").rstrip(".") or "0")
        photo = el.find(f"{P}photoOrganizerPhoto")
        if photo is not None:
            self._fit_photo(photo, w, h, photo.get("_aspect"))
        asset = el.find(f"{P}imageAsset")
        if asset is not None and asset.get("assetType") == "textarea":
            t = _unb64json(asset.get("text"))
            self._write_text(asset, w, h, t)

    @staticmethod
    def _set_box(el: ET.Element, left: float, top: float, w: float, h: float) -> None:
        el.set("x", _f(left + w / 2))
        el.set("y", _f(top + h / 2))
        el.set("width", _f(w))
        el.set("height", _f(h))

    @staticmethod
    def _new_container(left, top, w, h, tag="imageContainer", **extra) -> ET.Element:
        attrs = {"x": _f(left + w / 2), "y": _f(top + h / 2), "width": _f(w), "height": _f(h),
                 "fixedContent": "false", "fixedPosition": "false", XSI_TYPE: f"editor:{tag}"}
        attrs.update(extra)
        el = ET.Element(f"{P}{tag}", attrs)
        ET.SubElement(el, f"{P}rotation", {"angle": "0"})
        return el

    @staticmethod
    def _fit_photo(photo: ET.Element, w: float, h: float, aspect) -> None:
        """Remplissage (cover) centré du cadre w×h par une image de ratio `aspect` (largeur/hauteur)."""
        if aspect is None:
            pw, ph = float(photo.get("width")), float(photo.get("height"))
            aspect = pw / ph if ph else w / h
        aspect = float(aspect)
        if w / h > aspect:   # cadre plus large que l'image → on cale la largeur
            iw, ih = w, w / aspect
        else:
            iw, ih = h * aspect, h
        photo.set("width", _f(iw))
        photo.set("height", _f(ih))
        photo.set("offsetX", "0")
        photo.set("offsetY", "0")

    def add_photo(self, index: int, photo_id: str, left: float, top: float, width: float, height: float,
                  aspect: float, rotation: float = 0) -> int:
        el = self._new_container(left, top, width, height)
        if rotation:
            el.find(f"{P}rotation").set("angle", str(rotation))
        eff = ET.SubElement(el, f"{P}effects")
        ET.SubElement(eff, f"{P}externalFilterEffect", {"payload": ENHANCE_PAYLOAD})
        ph = ET.SubElement(el, f"{P}photoOrganizerPhoto", {
            "alpha": "255", "photoID": photo_id, "width": "0", "height": "0",
            "offsetX": "0", "offsetY": "0", "enhanced": "true"})
        self._fit_photo(ph, width, height, aspect)
        c = self._content(self.surface(index))
        c.append(el)
        return len(c) - 1

    def add_text(self, index: int, text: str, left: float, top: float, width: float, height: float,
                 font: str = "Abril Fatface", size_pt: float = 24, color: str = "#000000",
                 align: str = "center", bold: bool = False, italic: bool = False) -> int:
        el = self._new_container(left, top, width, height)
        asset = ET.SubElement(el, f"{P}imageAsset", {XSI_TYPE: "editor:textArea"})
        t = {"bold": bold, "italic": italic, "underline": False, "fontSize": f"{size_pt:g}pt",
             "fontSrc": font, "content": text, "identifier": None, "color": color,
             "horizontalAlignment": align, "hasTextRenderingIssue": False, "ppi": 300}
        self._write_text(asset, width, height, t)
        c = self._content(self.surface(index))
        c.append(el)
        return len(c) - 1

    def edit_text(self, index: int, element: int, **changes) -> None:
        el = list(self._content(self.surface(index)))[element]
        asset = el.find(f"{P}imageAsset")
        if asset is None or asset.get("assetType") != "textarea":
            raise ValueError("Cet élément n'est pas un texte")
        t = _unb64json(asset.get("text"))
        mapping = {"text": "content", "font": "fontSrc", "color": "color", "align": "horizontalAlignment",
                   "bold": "bold", "italic": "italic"}
        for k, v in changes.items():
            if v is None:
                continue
            if k == "size_pt":
                t["fontSize"] = f"{v:g}pt"
            elif k in mapping:
                t[mapping[k]] = v
        self._write_text(asset, float(el.get("width")), float(el.get("height")), t)

    @staticmethod
    def _write_text(asset: ET.Element, w: float, h: float, t: dict) -> None:
        t = dict(t)
        y = (t.get("position") or {}).get("y", "0in")  # léger décalage vertical posé par l'éditeur
        t["position"] = {"x": "0in", "y": y, "width": f"{w}in", "height": f"{h}in"}
        style = ("italic" if t.get("italic") else "normal")
        weight = "bold" if t.get("bold") else None
        field = {"fontSize": t["fontSize"], "fontStyle": style if not weight else f"{weight} {style}".replace(" normal", ""),
                 "fontFamily": t["fontSrc"], "content": t["content"], "color": f"rgb({t['color']})"}
        doc = {"version": "2.0", "document": {"surfaces": [{
            "name": "Front", "width": f"{w:.4f}in", "height": f"{h:.4f}in", "images": [], "itemReferences": [],
            "textAreas": [{"position": {"x": "0in", "y": y, "width": f"{w:.4f}in", "height": f"{h:.4f}in"},
                           "horizontalAlignment": t["horizontalAlignment"], "verticalAlignment": "top",
                           "textFields": [field], "zIndex": 0}]}]},
            "fontRepositoryUrl": FONT_REPO}
        comp = zlib.compressobj(9, zlib.DEFLATED, -15)
        raw = comp.compress(json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode()) + comp.flush()
        doc_uri = base64.b64encode(raw).decode()
        inner = ("https://uds.documents.cimpress.io/v3/instructions:preview?type=preview&documentUri="
                 + urllib.parse.quote(doc_uri, safe=""))
        asset.attrib.clear()
        asset.set(XSI_TYPE, "editor:textArea")
        asset.set("href", TEXT_RENDER_HREF)
        asset.set("type", "image/png")
        asset.set("ppi", "300")
        asset.set("instructionsKey", "instructions_uri")
        asset.set("instructionsValue", urllib.parse.quote(inner, safe=""))
        asset.set("assetType", "textarea")
        asset.set("text", _b64json(t))
        asset.set("alpha", "255")

    def set_background_color(self, index: int, color: str) -> None:
        s = self.surface(index)
        c = self._content(s)
        for el in list(c):
            if el.get("restriction") == "background":
                c.remove(el)
        bleed = s.find(f"{P}bleed")
        b = float(bleed.get("left")) if bleed is not None else 0.0
        W, H = float(s.get("width")), float(s.get("height"))
        el = self._new_container(-b, -b, W + 2 * b, H + 2 * b, tag="colorContainer",
                                 restriction="background", fillColor=color)
        el.set("fixedPosition", "true")
        ET.SubElement(el, f"{P}solidBrush", {"color": color})
        c.insert(0, el)

    # ---------------------------------------------------- pages (doubles pages)
    def spread_indices(self) -> list[int]:
        return [i for i, s in enumerate(self.surfaces) if s.get("target") == "spread"]

    def add_spreads(self, count: int = 1, after: int | None = None) -> list[int]:
        spreads = self.spread_indices()
        if not spreads:
            raise ValueError("Pas de double page modèle dans ce projet")
        model = self.surface(spreads[0])
        pos = (after if after is not None else spreads[-1]) + 1
        created = []
        for k in range(count):
            new = copy.deepcopy(model)
            c = self._content(new)
            for el in list(c):
                if el.get("restriction") != "background":
                    c.remove(el)
            self.surfaces_el.insert(pos + k, new)
            created.append(pos + k)
        self._relabel()
        return created

    def remove_page(self, index: int) -> None:
        s = self.surface(index)
        if s.get("target") != "spread":
            raise ValueError("Seules les doubles pages (spread) peuvent être supprimées")
        self.surfaces_el.remove(s)
        self._relabel()

    def move_page(self, index: int, to: int) -> None:
        s = self.surface(index)
        if s.get("target") != "spread" or self.surface(to).get("target") != "spread":
            raise ValueError("Seules les doubles pages peuvent être déplacées, entre doubles pages")
        self.surfaces_el.remove(s)
        self.surfaces_el.insert(to, s)
        self._relabel()

    def _relabel(self) -> None:
        n = 1
        for s in self.surfaces:
            t = s.get("target")
            if t == "page":
                s.set("label", str(n))
                n += 1
            elif t == "spread":
                s.set("label", f"{n} / {n + 1}")
                n += 2

    def page_count(self) -> int:
        return sum(1 if s.get("target") == "page" else 2 if s.get("target") == "spread" else 0
                   for s in self.surfaces)

    def reset_identity(self, title_b64: str | None = None) -> None:
        """Pour une copie : nouvel identifiant produit côté éditeur."""
        import uuid
        tag = self._meta_tag("productId")
        if tag is not None:
            tag.set("value", base64.b64encode(f"OE-{uuid.uuid4()}".encode()).decode())
