"""Serveur MCP Photobox — conception d'albums photo (aucune fonction d'achat).

Fonctionnement : on « ouvre » un album (chargé en mémoire), on le modifie avec les outils,
on vérifie avec `preview_pages`, puis on enregistre avec `save_album`.
Les modifications ne sont envoyées à Photobox qu'au moment de `save_album`.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Literal

import logging

from mcp.server.mcpserver import Image, MCPServer

from . import layout as L
from .albx import Album
from .auth import CONFIG_DIR
from .client import PhotoboxClient
from .render import Renderer

logging.getLogger("httpx").setLevel(logging.WARNING)

mcp = MCPServer(
    "photobox",
    instructions=(
        "Outils de conception d'albums photo Photobox. Unités : pouces, origine en haut à gauche "
        "de la page finie. Les pages sont numérotées par index (0 = couverture). "
        "Workflow : open_album → modifications → preview_pages pour vérifier → save_album. "
        "Rien n'est envoyé à Photobox avant save_album. Ce serveur ne fait AUCUN achat ni ajout au panier. "
        "Demander à l'utilisateur de fermer l'album dans l'éditeur web avant save_album "
        "(sinon l'éditeur peut écraser les changements)."
    ),
)

_client: PhotoboxClient | None = None
_renderer: Renderer | None = None
_open: dict[str, dict] = {}
ASPECTS_FILE = CONFIG_DIR / "photo-aspects.json"
BACKUP_DIR = CONFIG_DIR / "backups"
EDITOR_URL = "https://editor.photobox.fr/html5/?articleType=HardCoverPhotoBook&storedProductId={id}"


def client() -> PhotoboxClient:
    global _client
    if _client is None:
        _client = PhotoboxClient()
    return _client


def renderer() -> Renderer:
    global _renderer
    if _renderer is None:
        _renderer = Renderer(client())
    return _renderer


def _album(project_id: str) -> Album:
    if project_id not in _open:
        raise ValueError(f"Album {project_id} non ouvert : appelle open_album d'abord.")
    return _open[project_id]["album"]


def _touch(project_id: str) -> None:
    _open[project_id]["dirty"] = True


# ------------------------------------------------------------ ratios photos
def _load_aspects() -> dict:
    try:
        return json.loads(ASPECTS_FILE.read_text())
    except Exception:
        return {}


def _photo_info(photo_ids: list[str]) -> dict[str, dict]:
    """{photoId: {"aspect": float, "file": nom d'origine}} — mis en cache localement."""
    cache = _load_aspects()
    missing = [p for p in photo_ids if not isinstance(cache.get(p), dict)]
    for k in range(0, len(missing), 50):
        for info in client().get_uploads(missing[k:k + 50]):
            pid = info.get("uploadId") or info.get("imageId")
            w = info.get("visibleWidth") or info.get("originalWidth")
            h = info.get("visibleHeight") or info.get("originalHeight")
            if pid and w and h:
                cache[pid] = {"aspect": w / h, "file": info.get("localFileName"), "px": [w, h]}
    if missing:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        ASPECTS_FILE.write_text(json.dumps(cache))
    unknown = [p for p in photo_ids if not isinstance(cache.get(p), dict)]
    if unknown:
        raise ValueError(f"Photos introuvables dans ton stockage Photobox : {unknown}")
    return {p: cache[p] for p in photo_ids}


def _aspects(photo_ids: list[str]) -> dict[str, float]:
    return {p: v["aspect"] for p, v in _photo_info(photo_ids).items()}


# ================================================================== ALBUMS
@mcp.tool()
def list_albums() -> list[dict]:
    """Liste tes albums Photobox (id, titre, format, dates)."""
    return [{"id": p["id"], "title": p["title"], "papId": p["papId"],
             "created": p["timestampCreated"], "changed": p["timestampChanged"],
             "editorUrl": EDITOR_URL.format(id=p["id"])}
            for p in client().list_projects()]


@mcp.tool()
def open_album(project_id: str) -> dict:
    """Charge un album en mémoire pour le modifier. Retourne le résumé des pages."""
    meta = client().get_project(project_id)
    album = Album(client().get_project_albx(project_id))
    _open[project_id] = {"album": album, "meta": meta, "dirty": False}
    return album_overview(project_id)


@mcp.tool()
def album_overview(project_id: str) -> dict:
    """Vue d'ensemble compacte : pour chaque page, type, label et contenu (nb de photos, textes)."""
    a = _album(project_id)
    meta = _open[project_id]["meta"]
    pages = []
    for p in a.summary()["pages"]:
        els = p["elements"]
        pages.append({
            "page": p["page"], "type": p["type"], "label": p["label"],
            "size_in": [p["width"], p["height"]],
            "photos": sum(e["kind"] == "photo" for e in els),
            "empty_slots": sum(e["kind"] == "empty_photo_slot" for e in els),
            "texts": [e["content"] for e in els if e["kind"] == "text" and e.get("content")],
            "background": next((e.get("color") or e.get("assetId") for e in els if e.get("background")), None),
        })
    return {"id": project_id, "title": meta.get("title"), "papId": meta.get("papId"),
            "pageCount": a.page_count(), "unsavedChanges": _open[project_id]["dirty"], "pages": pages}


@mcp.tool()
def get_page(project_id: str, page: int) -> dict:
    """Détail des éléments d'une page (index `element`, cadre en pouces, type, photo, texte…)."""
    a = _album(project_id)
    s = a.surface(page)
    return {"page": page, "type": s.get("target"), "label": s.get("label"),
            "width": float(s.get("width")), "height": float(s.get("height")),
            "elements": a.elements(page)}


@mcp.tool()
def preview_pages(project_id: str, pages: list[int]) -> Image:
    """Aperçu PNG approximatif des pages demandées (état en mémoire, y compris non enregistré).
    Les textes sont dessinés avec une police générique. Max ~6 pages par appel conseillé."""
    a = _album(project_id)
    return Image(data=renderer().render_pages(a, pages), format="png")


@mcp.tool()
def save_album(project_id: str, title: str | None = None, force: bool = False) -> dict:
    """Enregistre l'album sur Photobox (sauvegarde locale de la version précédente au préalable).
    Refuse si l'album a été modifié ailleurs depuis l'ouverture, sauf force=True.
    Ferme l'album dans l'éditeur web avant d'enregistrer."""
    st = _open.get(project_id) or {}
    a = _album(project_id)
    meta = st["meta"]
    current = client().get_project(project_id)
    if not force and current.get("activeVersion") != meta.get("activeVersion"):
        return {"saved": False, "reason": "L'album a été modifié ailleurs (éditeur web ?) depuis son ouverture. "
                "Rouvre-le (open_album) ou relance avec force=True pour écraser."}
    bdir = BACKUP_DIR / project_id
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / f"{time.strftime('%Y%m%d-%H%M%S')}.xml").write_text(client().get_project_albx(project_id))
    new_title = title or meta["title"]
    client().update_project(project_id, new_title, meta["papId"], a.to_xml(), meta.get("projectPreviewImageId"))
    st["meta"] = client().get_project(project_id)
    st["dirty"] = False
    return {"saved": True, "title": new_title, "backup_dir": str(bdir), "editorUrl": EDITOR_URL.format(id=project_id)}


@mcp.tool()
def create_album_from(template_project_id: str, title: str, keep_content: bool = False) -> dict:
    """Crée un NOUVEL album à partir d'un album existant (même format, même nombre de pages).
    keep_content=False : vide toutes les pages (garde seulement les fonds). L'album est ouvert ensuite."""
    meta = client().get_project(template_project_id)
    album = Album(client().get_project_albx(template_project_id))
    album.reset_identity()
    if not keep_content:
        for i in range(len(album.surfaces)):
            album.clear_page(i, keep_background=True)
    created = client().create_project(title, meta["papId"], album.to_xml())
    new_id = created.get("id")
    return {"created": True, "id": new_id, "editorUrl": EDITOR_URL.format(id=new_id), **open_album(new_id)}


@mcp.tool()
def delete_album(project_id: str, confirm_title: str) -> dict:
    """Supprime définitivement un album. `confirm_title` doit être exactement son titre."""
    meta = client().get_project(project_id)
    if confirm_title != meta.get("title"):
        return {"deleted": False, "reason": f"Titre de confirmation incorrect (titre réel : {meta.get('title')!r})."}
    bdir = BACKUP_DIR / project_id
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / f"deleted-{time.strftime('%Y%m%d-%H%M%S')}.xml").write_text(client().get_project_albx(project_id))
    client().delete_project(project_id)
    _open.pop(project_id, None)
    return {"deleted": True, "backup_dir": str(bdir)}


# ================================================================== PHOTOS
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".tif", ".tiff", ".bmp"}


@mcp.tool()
def upload_photos(paths: list[str]) -> list[dict]:
    """Envoie des photos locales vers ton stockage Photobox. `paths` : fichiers ou dossiers
    (les dossiers sont parcourus, ordre alphabétique). Retourne photoId + ratio de chaque photo."""
    files: list[Path] = []
    for p in paths:
        pp = Path(p).expanduser()
        if pp.is_dir():
            files += sorted(f for f in pp.iterdir() if f.suffix.lower() in IMAGE_EXT)
        else:
            files.append(pp)
    out = []
    cache = _load_aspects()
    for f in files:
        try:
            r = client().upload_photo(f)
            info = r.get("info") or {}
            w = info.get("visibleWidth") or info.get("originalWidth")
            h = info.get("visibleHeight") or info.get("originalHeight")
            if w and h:
                cache[r["uploadId"]] = {"aspect": w / h, "file": f.name, "px": [w, h]}
            out.append({"file": str(f), "photoId": r["uploadId"], "width": w, "height": h})
        except Exception as e:
            out.append({"file": str(f), "error": str(e)})
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    ASPECTS_FILE.write_text(json.dumps(cache))
    return out


@mcp.tool()
def album_photos(project_id: str, only_unused: bool = False) -> list[dict]:
    """Photos rattachées à l'album (photothèque de l'album) avec leur usage et leur ratio."""
    a = _album(project_id)
    used: dict[str, list[int]] = {}
    for i, s in enumerate(a.surfaces):
        for ph in s.iter("{urn:albumprinter.com:product:2.0}photoOrganizerPhoto"):
            used.setdefault(ph.get("photoID"), []).append(i)
    ids = list(dict.fromkeys(a.stored_photo_ids() + list(used)))
    info = _photo_info(ids) if ids else {}
    asp = {p: v["aspect"] for p, v in info.items()}
    rows = [{"photoId": p, "file": info[p].get("file"), "aspect": round(asp[p], 3),
             "orientation": "paysage" if asp[p] > 1.05 else "portrait" if asp[p] < 0.95 else "carré",
             "usedOnPages": used.get(p, [])} for p in ids]
    return [r for r in rows if not (only_unused and r["usedOnPages"])]


@mcp.tool()
def preview_photos(photo_ids: list[str]) -> Image:
    """Planche contact des photos (vignettes numérotées dans l'ordre donné), pour choisir/ordonner."""
    from PIL import Image as PImage, ImageDraw
    import io
    r = renderer()
    r.prefetch_photos(photo_ids)
    cell, cols = 200, 5
    rows = (len(photo_ids) + cols - 1) // cols
    sheet = PImage.new("RGB", (cols * cell, rows * (cell + 18)), "white")
    d = ImageDraw.Draw(sheet)
    for k, pid in enumerate(photo_ids):
        im = r.photo(pid)
        x, y = (k % cols) * cell, (k // cols) * (cell + 18)
        if im is not None:
            im.thumbnail((cell - 8, cell - 8))
            sheet.paste(im.convert("RGB"), (x + (cell - im.width) // 2, y + (cell - im.height) // 2))
        d.text((x + 4, y + cell), f"{k}: {pid[:8]}", fill=(0, 0, 0))
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    return Image(data=buf.getvalue(), format="png")


# ================================================================== MISE EN PAGE
@mcp.tool()
def layout_photos(project_id: str, page: int, photo_ids: list[str],
                  side: Literal["left", "right", "both", "page"] = "both",
                  style: Literal["justified", "grid"] = "justified",
                  margin: float = 0.4, gap: float = 0.15, replace: bool = True,
                  area: dict | None = None) -> dict:
    """Place automatiquement des photos sur une page.
    - side : left/right = une moitié de double page ; both = toute la double page ; page = page simple/couverture.
    - style : justified = photos entières (sans recadrage) en lignes ; grid = grille régulière (recadrage).
    - replace : supprime d'abord les photos/emplacements de la zone concernée (textes et fond conservés).
    - area : zone personnalisée {left, top, width, height} en pouces (remplace side/margin).
    """
    a = _album(project_id)
    s = a.surface(page)
    W, H = float(s.get("width")), float(s.get("height"))
    box = L.Box(**area) if area else L.page_area(W, H, s.get("target"), side, margin)
    if replace:
        for el in reversed(a.elements(page)):
            if el["kind"] in ("photo", "empty_photo_slot"):
                b = el["box"]
                cx, cy = b["left"] + b["width"] / 2, b["top"] + b["height"] / 2
                if box.left <= cx <= box.left + box.width and box.top <= cy <= box.top + box.height:
                    a.remove_element(page, el["element"])
    asp = _aspects(photo_ids)
    boxes = (L.justified([asp[p] for p in photo_ids], box, gap) if style == "justified"
             else L.grid(len(photo_ids), box, gap))
    placed = []
    for pid, b in zip(photo_ids, boxes):
        idx = a.add_photo(page, pid, b.left, b.top, b.width, b.height, asp[pid])
        placed.append({"element": idx, "photoId": pid,
                       "box": {k: round(getattr(b, k), 3) for k in ("left", "top", "width", "height")}})
    _touch(project_id)
    return {"page": page, "placed": placed}


@mcp.tool()
def add_photo(project_id: str, page: int, photo_id: str, left: float, top: float,
              width: float, height: float | None = None, rotation: float = 0) -> dict:
    """Ajoute une photo dans un cadre précis (pouces). Sans `height`, garde les proportions de la photo."""
    a = _album(project_id)
    asp = _aspects([photo_id])[photo_id]
    h = height if height is not None else width / asp
    idx = a.add_photo(page, photo_id, left, top, width, h, asp, rotation)
    _touch(project_id)
    return {"element": idx}


@mcp.tool()
def add_text(project_id: str, page: int, text: str, left: float, top: float, width: float, height: float,
             font: str = "Abril Fatface", size_pt: float = 24, color: str = "#000000",
             align: Literal["left", "center", "right"] = "center",
             bold: bool = False, italic: bool = False) -> dict:
    """Ajoute un bloc de texte (titre, légende…). Couleur en hexadécimal. `\\n` pour aller à la ligne."""
    idx = _album(project_id).add_text(page, text, left, top, width, height, font, size_pt, color, align, bold, italic)
    _touch(project_id)
    return {"element": idx}


@mcp.tool()
def edit_text(project_id: str, page: int, element: int, text: str | None = None, font: str | None = None,
              size_pt: float | None = None, color: str | None = None,
              align: Literal["left", "center", "right"] | None = None,
              bold: bool | None = None, italic: bool | None = None) -> dict:
    """Modifie un texte existant (seuls les paramètres fournis changent)."""
    _album(project_id).edit_text(page, element, text=text, font=font, size_pt=size_pt, color=color,
                                 align=align, bold=bold, italic=italic)
    _touch(project_id)
    return {"ok": True}


@mcp.tool()
def move_element(project_id: str, page: int, element: int, left: float | None = None, top: float | None = None,
                 width: float | None = None, height: float | None = None, rotation: float | None = None) -> dict:
    """Déplace / redimensionne / fait pivoter un élément (photo, texte…). Une photo est recadrée pour remplir."""
    _album(project_id).move_element(page, element, left, top, width, height, rotation)
    _touch(project_id)
    return {"ok": True}


@mcp.tool()
def swap_photo(project_id: str, page: int, element: int, photo_id: str) -> dict:
    """Remplace la photo d'un cadre (ou remplit un emplacement vide) en gardant le cadre."""
    a = _album(project_id)
    el = a.elements(page)[element]
    b = el["box"]
    a.remove_element(page, element)
    asp = _aspects([photo_id])[photo_id]
    idx = a.add_photo(page, photo_id, b["left"], b["top"], b["width"], b["height"], asp, el["rotation"])
    # remettre à la même profondeur
    from .albx import P
    content = a._content(a.surface(page))
    node = list(content)[idx]
    content.remove(node)
    content.insert(element, node)
    _touch(project_id)
    return {"element": element}


@mcp.tool()
def remove_elements(project_id: str, page: int, elements: list[int]) -> dict:
    """Supprime des éléments d'une page (indices de get_page)."""
    a = _album(project_id)
    for e in sorted(set(elements), reverse=True):
        a.remove_element(page, e)
    _touch(project_id)
    return {"removed": sorted(set(elements))}


@mcp.tool()
def clear_page(project_id: str, page: int, keep_background: bool = True) -> dict:
    """Vide une page (photos, textes, décorations). Garde le fond par défaut."""
    _album(project_id).clear_page(page, keep_background)
    _touch(project_id)
    return {"ok": True}


@mcp.tool()
def set_background_color(project_id: str, pages: list[int], color: str) -> dict:
    """Remplace le fond des pages par une couleur unie (hexadécimal, ex. #f5efe6)."""
    a = _album(project_id)
    for p in pages:
        a.set_background_color(p, color)
    _touch(project_id)
    return {"ok": True}


@mcp.tool()
def add_spreads(project_id: str, count: int = 1, after_page: int | None = None) -> dict:
    """Ajoute des doubles pages vides (2 pages chacune). Attention aux limites de pages du produit."""
    a = _album(project_id)
    created = a.add_spreads(count, after_page)
    _touch(project_id)
    return {"created_pages": created, "pageCount": a.page_count()}


@mcp.tool()
def remove_spread(project_id: str, page: int) -> dict:
    """Supprime une double page."""
    a = _album(project_id)
    a.remove_page(page)
    _touch(project_id)
    return {"pageCount": a.page_count()}


@mcp.tool()
def move_spread(project_id: str, page: int, to: int) -> dict:
    """Déplace une double page à une autre position (index de page)."""
    _album(project_id).move_page(page, to)
    _touch(project_id)
    return {"ok": True}
