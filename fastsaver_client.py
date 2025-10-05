# fastsaver_client.py
# -*- coding: utf-8 -*-

import os
import re
import json
from typing import Dict, Any, List, Optional
from urllib.parse import urlencode

import aiohttp
import requests

__all__ = [
    "fs_fetch_best",
    "download_to_temp",
    "FSAPIError",
    "FSNoPoints",
]

class FSAPIError(Exception):
    """FastSaver API umumiy xatolari"""
    pass

class FSNoPoints(FSAPIError):
    """FastSaver balingiz tugagan holat"""
    pass

def _get_fs_token() -> str:
    # Tokenni har gal muhitdan o‘qiydi — .env qachon yuklansa ham ishlaydi
    return os.getenv("FASTSAVER_TOKEN", "") or os.getenv("FASTSAVER_API_KEY", "")

def _get_fs_debug() -> bool:
    return os.getenv("FASTSAVER_DEBUG", "0") == "1"

FS_TIMEOUT = int(os.getenv("FASTSAVER_TIMEOUT", "25"))

_DEFAULT_BASES = [
    "https://fastsaverapi.com",
    "https://api.fastsaverapi.com",
    "https://beta.fastsaverapi.com",
]

_ENV_BASES = [
    b.strip()
    for b in os.getenv("FASTSAVER_BASES", "").split(",")
    if b.strip()
]
BASES = _ENV_BASES if _ENV_BASES else _DEFAULT_BASES

COMMON_PATHS = [
    "/api/fetch",
    "/api/download",
    "/fetch",
    "/download",
]

PLATFORM_PATHS = [
    "/{p}",
    "/{p}/download",
    "/api/{p}",
    "/api/{p}/download",
    "/v1/{p}",
    "/v1/{p}/download",
    # tez-tez uchraydiganlari:
    "/instagram",
    "/instagram/download",
    "/tiktok",
    "/tiktok/download",
]

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

def _dbg(msg: str):
    if _get_fs_debug():
        print(f"[FastSaver DEBUG] {msg}")

def _platform_from_url(u: str) -> str:
    lo = u.lower()
    if "instagram." in lo:
        return "instagram"
    if "tiktok." in lo or "vm.tiktok." in lo or "vt.tiktok." in lo:
        return "tiktok"
    return "generic"

def _mask_token(tok: str) -> str:
    if not tok:
        return ""
    if len(tok) <= 6:
        return tok[0:1] + "***"
    return tok[:3] + "..." + tok[-3:]

def _pick_best_variant(variants: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not variants:
        return None

    def as_int(v):
        try:
            return int(v) if v is not None else None
        except:
            return None

    def score(v: Dict[str, Any]) -> int:
        url = (v.get("url") or "").lower()
        width = as_int(v.get("width"))
        height = as_int(v.get("height"))
        fps = as_int(v.get("fps"))
        q = str(v.get("quality") or "")

        if not height or not width:
            m = re.search(r"(\d{3,4})p", q) or re.search(r"(\d{3,4})p", url)
            if m:
                height = int(m.group(1))
            m2 = re.search(r"(\d{3,4})x(\d{3,4})", q) or re.search(r"(\d{3,4})x(\d{3,4})", url)
            if m2:
                width = int(m2.group(1))
                height = int(m2.group(2))

        if fps is None:
            m3 = re.search(r"(\d{2,3})\s*fps", q) or re.search(r"(\d{2,3})\s*fps", url)
            if m3:
                fps = int(m3.group(1))
            else:
                m4 = re.search(r"[p\-_\.](\d{2})\b", url)
                if m4:
                    fps = int(m4.group(1))

        s = 0
        if height: s += height * 5
        if width:  s += width
        if fps:    s += fps * 20
        if url.endswith(".mp4"): s += 200
        if "1080" in url or "1080" in q: s += 300
        if "60" in q: s += 120
        return s

    variants_sorted = sorted(variants, key=score, reverse=True)
    return variants_sorted[0]

def _extract_from_json(j: Any) -> List[Dict[str, Any]]:
    urls: List[Dict[str, Any]] = []

    def push(u: str, meta: Dict[str, Any] = None):
        if not u:
            return
        lo = u.lower()
        if any(lo.endswith(ext) for ext in (".mp4", ".m4v", ".mov", ".webm", ".jpg", ".jpeg", ".png", ".webp")):
            item = {"url": u}
            if meta: item.update(meta)
            urls.append(item)

    def walk(x: Any):
        if isinstance(x, dict):
            for k, v in x.items():
                if isinstance(v, str) and "url" in k.lower():
                    push(v, {})
                elif isinstance(v, (dict, list)):
                    walk(v)
            if "url" in x and isinstance(x["url"], str):
                push(x["url"], {
                    "width": x.get("width"),
                    "height": x.get("height"),
                    "fps": x.get("fps"),
                    "quality": x.get("quality"),
                })
        elif isinstance(x, list):
            for i in x: walk(i)

    walk(j)

    # odatiy massiv kalitlar
    for key in ["medias", "variants", "links", "result", "results", "data", "items", "formats"]:
        arr = j.get(key) if isinstance(j, dict) else None
        if isinstance(arr, list):
            for it in arr:
                if isinstance(it, str):
                    push(it, {})
                elif isinstance(it, dict):
                    u = it.get("url") or it.get("download_url") or it.get("src") or it.get("href")
                    if isinstance(u, str):
                        push(u, {
                            "width": it.get("width"),
                            "height": it.get("height"),
                            "fps": it.get("fps"),
                            "quality": it.get("quality") or it.get("quality_label"),
                        })
    # dublikatlarni olib tashlaymiz
    seen, uniq = set(), []
    for it in urls:
        if it["url"] not in seen:
            uniq.append(it); seen.add(it["url"])
    return uniq

async def _try_once(session: aiohttp.ClientSession, base: str, path: str, url: str) -> Dict[str, Any]:
    tok = _get_fs_token()
    if not tok:
        raise FSAPIError("FASTSAVER_TOKEN topilmadi (env).")

    full = base.rstrip("/") + path
    q = {"token": tok, "url": url}
    headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}

    # GET
    try:
        u = full + "?" + urlencode(q)
        _dbg(f"GET {u.replace(tok, _mask_token(tok))}")
        async with session.get(u, timeout=FS_TIMEOUT, headers=headers) as resp:
            txt = await resp.text()
            if resp.status == 400 and "Not enough points" in txt:
                raise FSNoPoints("Not enough points.")
            if resp.status == 404:
                raise FSAPIError(f"Bad response [404]: {txt[:160]}")
            if resp.status >= 400:
                raise FSAPIError(f"Bad response [{resp.status}]: {txt[:160]}")
            try:
                j = json.loads(txt)
            except Exception:
                raise FSAPIError(f"Non-JSON response: {txt[:160]}")
            _dbg(f"json={txt[:280]}")
            return j
    except (FSNoPoints, FSAPIError):
        raise
    except Exception as e:
        _dbg(f"GET failed: {e}")

    # POST JSON
    try:
        _dbg(f"POST {full} (json)")
        async with session.post(full, json=q, timeout=FS_TIMEOUT, headers=headers) as resp:
            txt = await resp.text()
            if resp.status == 400 and "Not enough points" in txt:
                raise FSNoPoints("Not enough points.")
            if resp.status == 404:
                raise FSAPIError(f"Bad response [404]: {txt[:160]}")
            if resp.status >= 400:
                raise FSAPIError(f"Bad response [{resp.status}]: {txt[:160]}")
            j = json.loads(txt)
            _dbg(f"json={txt[:280]}")
            return j
    except (FSNoPoints, FSAPIError):
        raise
    except Exception as e:
        _dbg(f"POST json failed: {e}")

    # POST form
    try:
        _dbg(f"POST {full} (form)")
        form_headers = dict(headers)
        form_headers["Content-Type"] = "application/x-www-form-urlencoded"
        async with session.post(full, data=q, timeout=FS_TIMEOUT, headers=form_headers) as resp:
            txt = await resp.text()
            if resp.status == 400 and "Not enough points" in txt:
                raise FSNoPoints("Not enough points.")
            if resp.status == 404:
                raise FSAPIError(f"Bad response [404]: {txt[:160]}")
            if resp.status >= 400:
                raise FSAPIError(f"Bad response [{resp.status}]: {txt[:160]}")
            j = json.loads(txt)
            _dbg(f"json={txt[:280]}")
            return j
    except (FSNoPoints, FSAPIError):
        raise
    except Exception as e:
        _dbg(f"POST form failed: {e}")

    raise FSAPIError("All methods failed for single endpoint")

def _candidate_paths(platform: str) -> List[str]:
    paths = list(COMMON_PATHS)
    if platform != "generic":
        for pat in PLATFORM_PATHS:
            if "{p}" in pat:
                paths.append(pat.format(p=platform))
            else:
                paths.append(pat)
    # dublikatlarni yo‘qotamiz
    uniq = []
    for p in paths:
        if p not in uniq:
            uniq.append(p)
    return uniq

async def fs_fetch_best(url: str) -> Dict[str, Any]:
    tok = _get_fs_token()
    if not tok:
        raise FSAPIError("FASTSAVER_TOKEN env yo'q.")

    platform = _platform_from_url(url)
    paths = _candidate_paths(platform)

    last_err: Optional[Exception] = None
    async with aiohttp.ClientSession(headers={"User-Agent": UA}) as session:
        for base in BASES:
            for path in paths:
                try:
                    j = await _try_once(session, base, path, url)
                    variants = _extract_from_json(j)
                    if not variants:
                        msg = (j.get("message") or j.get("detail") or j.get("error") or "")
                        if "Not enough points" in str(msg):
                            raise FSNoPoints(msg)
                        raise FSAPIError("No media variants returned by API.")
                    best = _pick_best_variant(variants)
                    if not best:
                        raise FSAPIError("Failed to pick best variant.")
                    return {
                        "direct_url": best["url"],
                        "via": "api",
                        "base_used": base + path,
                        "raw": j,
                    }
                except FSNoPoints as e:
                    _dbg(f"endpoint failed (NoPoints): {base}{path} -> {e}")
                    raise
                except Exception as e:
                    last_err = e
                    _dbg(f"endpoint failed: {base}{path} -> {e}")
                    continue

    raise FSAPIError(f"All endpoints failed. Last error: {last_err}")

def download_to_temp(url: str, suffix: str = ".mp4") -> str:
    import tempfile, os

    headers = {"User-Agent": UA, "Accept": "*/*"}
    ref = None
    lo = url.lower()
    if "tiktok" in lo:
        ref = "https://www.tiktok.com/"
    elif "instagram" in lo or "cdninstagram" in lo:
        ref = "https://www.instagram.com/"
    if ref:
        headers["Referer"] = ref

    tmpdir = tempfile.mkdtemp(prefix="fsapi_")
    path = os.path.join(tmpdir, f"media{suffix}")

    with requests.get(url, headers=headers, stream=True, timeout=max(8, FS_TIMEOUT)) as r:
        if r.status_code == 403:
            raise FSAPIError("Direct download failed [HTTP 403] body=URL signature mismatch")
        if r.status_code >= 400:
            raise FSAPIError(f"Direct download failed [{r.status_code}]")
        with open(path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
    return path
