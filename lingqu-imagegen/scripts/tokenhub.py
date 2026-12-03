"""Shared authentication and error reporting for Lingqu TokenHub."""
import json
import os
import re
from urllib.request import HTTPRedirectHandler

API_BASE = "https://tokenhub.wetok.ai/v1/"
KEY = "TOKENHUB_API_KEY"
MAX_ERROR = 64 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def require_key():
    key = ""
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
                value, _ = winreg.QueryValueEx(env, KEY)
                if isinstance(value, str):
                    key = value.strip()
        except FileNotFoundError:
            pass
    key = key or os.environ.get(KEY, "").strip()
    if not key:
        raise ValueError(f"未找到 {KEY}，未发送请求。")
    if not key.isascii() or any(char.isspace() for char in key):
        raise ValueError(f"{KEY} 格式无效，未发送请求。")
    return key


def _safe_error_text(value, key, limit=500):
    if type(value) not in (str, int):
        return ""
    text = str(value).replace(key, "[已隐藏]")
    text = re.sub(r"(?i)\bBearer\s+[^\s,;]+|\b(?:sk|tk|sess)-[A-Za-z0-9_-]{8,}", "[已隐藏]", text)
    text = re.sub(r"https?://[^\s]+", "[链接已隐藏]", text, flags=re.I)
    return " ".join(text.split())[:limit]


def describe_http_error(error, key):
    """Read a bounded error response; never expose request headers or raw HTML."""
    status = error.code
    headers = error.headers
    request_id = headers.get("x-request-id") or headers.get("request-id") or headers.get("x-oneapi-request-id")
    try:
        raw = error.read(MAX_ERROR + 1)
    except OSError:
        raw = b""
    finally:
        error.close()
    if len(raw) > MAX_ERROR:
        raw = b""

    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError):
        payload = None
    code = ""
    message = ""
    if isinstance(payload, dict):
        nested = payload.get("error")
        record = nested if isinstance(nested, dict) else payload
        code = _safe_error_text(record.get("code"), key, 80)
        for value in (record.get("message"), record.get("detail"), nested):
            message = _safe_error_text(value, key)
            if message:
                break
        request_id = request_id or record.get("request_id") or payload.get("request_id")
    elif headers.get_content_type() == "text/plain":
        message = _safe_error_text(raw.decode("utf-8", errors="replace"), key)

    label = f"灵渠返回 HTTP {status}"
    if code:
        label += f"（{code}）"
    label += f"：{message or '服务未返回可读的错误详情'}"
    if isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", request_id) and request_id not in message:
        label += f"（请求 ID：{_safe_error_text(request_id, key, 128)}）"
    return label
