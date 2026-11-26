"""Client des APIs internes utilisées par l'éditeur Photobox (plateforme Albelli)."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx

from .auth import get_access_token

PROJECTS_API = "https://savedprojects.ebt.infra.photos/api/v2/"
STORAGE_API = "https://storage.organise.photos"
CHANNEL = "photobox.fr"
USER_AGENT_NAME = "HTML5 Photobook Editor"
APP_VERSION = "7.959.0"


class PhotoboxError(RuntimeError):
    pass


class PhotoboxClient:
    def __init__(self, channel: str = CHANNEL):
        self.channel = channel
        self.http = httpx.Client(timeout=120)

    # ------------------------------------------------------------------ utils
    def _headers(self, extra: dict | None = None) -> dict:
        token, _ = get_access_token()
        h = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "X-CorrelationId": str(uuid.uuid4()),
        }
        if extra:
            h.update(extra)
        return h

    @property
    def account_id(self) -> str:
        return get_access_token()[1]

    def _req(self, method: str, url: str, **kw) -> httpx.Response:
        headers = self._headers(kw.pop("headers", None))
        r = self.http.request(method, url, headers=headers, **kw)
        if r.status_code >= 400:
            raise PhotoboxError(f"{method} {url} -> {r.status_code}: {r.text[:500]}")
        return r

    # --------------------------------------------------------------- projets
    def list_projects(self, limit: int = 200, skip: int = 0) -> list[dict]:
        agents = quote(json.dumps([USER_AGENT_NAME, "NeXt Editor Web"]))
        url = f"{PROJECTS_API}projects/{self.account_id}?skip={skip}&limit={limit}&userAgents={agents}"
        return self._req("GET", url).json().get("projects", [])

    def list_project_titles(self) -> list[dict]:
        return self._req("GET", f"{PROJECTS_API}projects/{self.account_id}/titles").json().get("projects", [])

    def get_project(self, project_id: str) -> dict:
        return self._req("GET", f"{PROJECTS_API}project/{project_id}").json()

    def get_project_albx(self, project_id: str) -> str:
        r = self._req("GET", f"{PROJECTS_API}project/data/{project_id}", headers={"Accept": "*/*"})
        return r.text

    def _project_body(self, title: str, pap_id: str, albx: str, preview_image_id: str | None) -> str:
        project = {"title": title, "channel": self.channel, "papId": pap_id, "useragent": USER_AGENT_NAME}
        if preview_image_id:
            project["projectPreviewImageId"] = preview_image_id
        return json.dumps({"project": project, "projectFile": {"ALBX": albx}})

    def create_project(self, title: str, pap_id: str, albx: str, preview_image_id: str | None = None) -> dict:
        body = self._project_body(title, pap_id, albx, preview_image_id)
        r = self._req("POST", f"{PROJECTS_API}project/withprojectfile",
                      content=body, headers={"Content-Type": "application/json"})
        return r.json()

    def update_project(self, project_id: str, title: str, pap_id: str, albx: str,
                       preview_image_id: str | None = None) -> dict | None:
        body = self._project_body(title, pap_id, albx, preview_image_id)
        r = self._req("PATCH", f"{PROJECTS_API}project/{project_id}/withprojectfile",
                      content=body, headers={"Content-Type": "application/json"})
        return r.json() if r.content else None

    def delete_project(self, project_id: str) -> None:
        self._req("DELETE", f"{PROJECTS_API}project/{project_id}")

    # ----------------------------------------------------------------- photos
    def upload_photo(self, path: str | Path) -> dict:
        """Upload d'une image (même séquence que l'éditeur). Retourne les infos de l'upload."""
        path = Path(path).expanduser()
        data = path.read_bytes()
        md5 = base64.b64encode(hashlib.md5(data).digest()).decode()
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        j = {"Content-Type": "application/json"}

        start = self._req("POST", f"{STORAGE_API}/api/v1/uploads", headers=j, json={
            "localFileName": path.name, "mimeType": mime, "fileSizeInBytes": len(data),
            "base64MD5Hash": md5, "neverLinkToUser": False, "storageFileType": "ImageOriginal",
            "channel": self.channel, "applicationName": USER_AGENT_NAME, "applicationVersion": APP_VERSION,
        }).json()
        upload_id = start["id"]

        url = self._req("POST", f"{STORAGE_API}/api/v1/uploads/{upload_id}/getUploadUrl", headers=j,
                        json={"parts": [{"number": 1, "contentMd5": md5}]}).json()["parts"][0]["url"]

        put = self.http.put(url, content=data, headers={
            "Accept": "application/json", "Content-MD5": md5,
            "Content-Type": "application/octet-stream; charset=UTF-8"})
        if put.status_code >= 400:
            raise PhotoboxError(f"PUT S3 -> {put.status_code}: {put.text[:300]}")
        etag = put.headers.get("ETag", "unknown")

        self._req("POST", f"{STORAGE_API}/api/v1/uploads/{upload_id}/endUpload", headers=j,
                  json={"parts": [{"number": 1, "eTag": etag}]})

        info = None
        for _ in range(20):  # attendre le traitement (dimensions / vignettes)
            res = self.get_uploads([upload_id])
            info = res[0] if isinstance(res, list) and res else res
            if info and (info.get("width") or info.get("dimensions")):
                break
            time.sleep(1.5)
        return {"uploadId": upload_id, "fileName": path.name, "info": info}

    def get_uploads(self, upload_ids: list[str]) -> list[dict]:
        q = "returnMD5Checksum=true&returnDimensions=true&returnThumbnailGenerationStatus=true&ignoreMissingUploads=true"
        return self._req("POST", f"{STORAGE_API}/api/v1/getuploads?{q}",
                         headers={"Content-Type": "application/json"}, json=upload_ids).json()

    def list_images(self, **params) -> dict:
        qs = "&".join(f"{k}={v}" for k, v in params.items())
        url = f"{STORAGE_API}/api/v1/uploads/getimages" + (f"?{qs}" if qs else "")
        return self._req("GET", url).json()

    def delete_images(self, image_ids: list[str]) -> None:
        self._req("DELETE", f"{STORAGE_API}/api/v1/uploads/images",
                  headers={"Content-Type": "application/json"}, json=image_ids)
