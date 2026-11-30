import json
import logging
import re
from urllib.parse import parse_qs, quote, urljoin, urlparse

import httpx

logger = logging.getLogger(__name__)

# Regular expressions for signature and timestamp attributes
_SG = re.compile(r'data-n-a-sg="([^"]+)"')
_TS = re.compile(r'data-n-a-ts="([^"]+)"')

BATCHEXECUTE_URL = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
RSS_ARTICLE_URL = "https://news.google.com/rss/articles/{id}"

_GARTURLREQ_CTX = [
    ["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1, None, None, None, None, None, 0, 1],
    "X",
    "X",
    1,
    [1, 1, 1],
    1,
    1,
    None,
    0,
    0,
    None,
    0,
]


def _article_id(source_url: str) -> str | None:
    try:
        url = urlparse(source_url)
        path = url.path.split("/")
        if (
            url.hostname == "news.google.com"
            and len(path) > 1
            and path[-2] in ("articles", "read")
        ):
            return path[-1] or None
    except Exception:
        return None
    return None


def _params_page_url(art_id: str, source_url: str | None = None) -> str:
    hl, gl, ceid = "en-US", "US", "US:en"
    if source_url:
        qs = parse_qs(urlparse(source_url).query)
        if qs.get("hl"):
            hl = qs["hl"][0]
        if qs.get("gl"):
            gl = qs["gl"][0]
        if qs.get("ceid"):
            ceid = qs["ceid"][0]
    return (
        f"{RSS_ARTICLE_URL.format(id=art_id)}"
        f"?hl={quote(hl, safe='')}&gl={quote(gl, safe='')}&ceid={quote(ceid, safe='')}"
    )


def _parse_signature(html: str) -> tuple[str, str] | None:
    sg_m = _SG.search(html)
    ts_m = _TS.search(html)
    if sg_m and ts_m:
        return sg_m.group(1), ts_m.group(1)
    return None


def decode_google_news_url(source_url: str) -> dict:
    """Pure-Python decoder for Google News RSS article URLs to canonical target URLs (e.g. LinkedIn).

    Replaces binary dependencies like selectolax.lexbor to eliminate DLL load blocks
    by Windows Application Control.
    """
    art_id = _article_id(source_url)
    if not art_id:
        return {"success": False, "message": "Invalid Google News URL format."}

    current = _params_page_url(art_id, source_url)
    try:
        with httpx.Client(follow_redirects=True, timeout=10.0) as client:
            resp = client.get(current)
            if not resp.is_success:
                return {"success": False, "message": "Failed to fetch data attributes"}

            parsed = _parse_signature(resp.text)
            if not parsed:
                return {"success": False, "message": "Signature not found"}
            sig, ts = parsed

            inner = [
                "garturlreq",
                _GARTURLREQ_CTX,
                art_id,
                int(ts) if str(ts).isdigit() else ts,
                sig,
            ]
            envelopes = [
                ["Fbv4je", json.dumps(inner, separators=(",", ":")), None, "0"]
            ]
            body = f"f.req={quote(json.dumps([envelopes], separators=(',', ':')))}"

            b_resp = client.post(
                BATCHEXECUTE_URL,
                headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
                content=body,
            )
            b_resp.raise_for_status()

            text = b_resp.text
            if "\n\n" in text:
                text = text.split("\n\n", 1)[1]
            text = text.lstrip()
            if text.startswith(")]}'"):
                text = text.split("\n", 1)[1] if "\n" in text else text[4:]
                text = text.lstrip()

            rows = json.loads(text)
            for row in rows:
                if isinstance(row, list) and len(row) >= 3:
                    payload = row[2]
                    if isinstance(payload, str):
                        payload = json.loads(payload)
                    if isinstance(payload, list) and payload and payload[0] == "garturlres":
                        return {"success": True, "decoded_url": payload[1]}

    except Exception as e:
        logger.debug(f"Error decoding Google News URL ({source_url}): {e}")
        return {"success": False, "message": str(e)}

    return {"success": False, "message": "Decoding failed"}
