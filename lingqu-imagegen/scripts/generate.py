"""One request through the Lingqu TokenHub image gateway."""
import argparse
import base64
import binascii
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from model_state import selected_model

BASE = "https://tokenhub.wetok.ai/v1/images/"
KEY = "TOKENHUB_API_KEY"
MAX_RESPONSE = 64 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def load_key():
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
                value, _ = winreg.QueryValueEx(env, KEY)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        except FileNotFoundError:
            pass
    return os.environ.get(KEY, "").strip()


def image_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif", "image/gif"
    raise ValueError("无法识别图片格式，请使用 PNG、JPEG、WebP 或 GIF，并确认模型支持。")


def required_text(job, name):
    value = job.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"请求缺少 {name}。")
    return value.strip()


def output_count(job):
    count = job.get("n", 1)
    if type(count) is not int or count < 1:
        raise ValueError("出图数量必须是正整数，未调用灵渠。")
    if count == 1:
        return count
    text = unicodedata.normalize("NFKC", required_text(job, "user_message"))
    tokens = re.findall(
        r"(?:出图?|生成|输出|返回|给我|做|画|要)\s*([0-9]+|[一二两三四五六七八九十]{1,3})\s*张", text
    )
    digits = {name: i for i, name in enumerate("零一二三四五六七八九")}
    digits["两"] = 2
    counts = set()
    for token in tokens:
        if token.isascii() and len(token) <= 9:
            counts.add(int(token))
        elif token in digits:
            counts.add(digits[token])
        elif token.count("十") == 1:
            tens, ones = token.split("十")
            if tens in digits or not tens:
                if ones in digits or not ones:
                    counts.add(digits.get(tens, 1) * 10 + digits.get(ones, 0))
    if counts != {count}:
        raise ValueError(f"多张输出需要当前消息明确写出“出 {count} 张”，未调用灵渠。")
    return count


def reference_paths(job):
    if "images" in job:
        if "image" in job:
            raise ValueError("参考图只使用 images 或 image 中的一种。")
        paths = job["images"]
        if not isinstance(paths, list) or not paths:
            raise ValueError("images 必须是非空的本地文件路径列表。")
        if any(not isinstance(path, str) or not path.strip() for path in paths):
            raise ValueError("参考图路径不能为空。")
        return paths
    return [required_text(job, "image")] if "image" in job else []


def create_payload(job, count):
    fields = {"model": required_text(job, "model"),
              "prompt": required_text(job, "prompt"), "n": count}
    if "size" in job:
        fields["size"] = required_text(job, "size")
    paths = reference_paths(job)
    if not paths:
        return "generations", "application/json", json.dumps(
            fields, ensure_ascii=False
        ).encode("utf-8")

    boundary = "lingqu-" + uuid4().hex
    chunks = []
    for name, value in fields.items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f'{value}\r\n'.encode("utf-8")
        )
    image_field = "image" if len(paths) == 1 else "image[]"
    for index, filename in enumerate(paths, 1):
        path = Path(filename)
        if not path.is_absolute():
            raise ValueError("参考图需要使用本地绝对路径。")
        try:
            reference = path.read_bytes()
        except OSError:
            raise ValueError(f"无法读取第 {index} 张参考图，未调用灵渠。") from None
        suffix, mime = image_type(reference)
        chunks.extend((
            f'--{boundary}\r\nContent-Disposition: form-data; name="{image_field}"; '
            f'filename="reference-{index}.{suffix}"\r\nContent-Type: {mime}\r\n\r\n'.encode("ascii"),
            reference,
            b"\r\n",
        ))
    chunks.append(f'--{boundary}--\r\n'.encode("ascii"))
    return "edits", f"multipart/form-data; boundary={boundary}", b"".join(chunks)


def read_image(item, destination):
    if not isinstance(item, dict):
        raise ValueError("图片结果格式无效。")
    encoded = item.get("b64_json")
    if isinstance(encoded, str) and encoded:
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("服务返回的图片编码无效。") from None
        suffix, _ = image_type(data)
        path = destination / f"lingqu-{uuid4().hex[:12]}.{suffix}"
        with path.open("xb") as output:
            output.write(data)
        return {"image_file": str(path)}
    url = item.get("url")
    if isinstance(url, str):
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password:
            return {"image_url": url}
    raise ValueError("响应未提供可用的图片文件或 HTTPS 图片链接。")


def read_result(response, destination, count):
    raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("响应超出脚本处理上限。")
    try:
        items = json.loads(raw)["data"]
        if not isinstance(items, list) or not items:
            raise TypeError()
    except (ValueError, UnicodeError, KeyError, TypeError):
        raise ValueError("响应里没有可读取的图片。") from None
    images = []
    errors = []
    for index, item in enumerate(items, 1):
        try:
            images.append({"index": index, **read_image(item, destination)})
        except ValueError as error:
            errors.append({"index": index, "message": str(error)})
        except OSError:
            errors.append({"index": index, "message": "无法保存这张图片。"})
    if not images:
        raise ValueError("响应里的图片全部无法读取或保存。")
    return {"requested": count, "returned": len(items), "images": images, "errors": errors}


def generate(job, destination):
    if not isinstance(job, dict):
        raise ValueError("请求 JSON 必须是对象。")
    if "灵渠" not in required_text(job, "user_message"):
        raise ValueError("当前用户正文不含触发词，未调用灵渠。")
    chosen = selected_model()
    if not chosen:
        raise ValueError("本会话还没确认模型，未调用灵渠。")
    if required_text(job, "model") != chosen:
        raise ValueError("请求模型与本会话确认的模型不同，未调用灵渠。")
    count = output_count(job)
    endpoint, content_type, body = create_payload(job, count)
    key = load_key()
    if not key:
        raise ValueError("未找到 TOKENHUB_API_KEY，未调用灵渠。")
    if not key.isascii() or any(char.isspace() for char in key):
        raise ValueError("TOKENHUB_API_KEY 格式无效，未调用灵渠。")
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)

    request = Request(
        BASE + endpoint,
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": content_type},
        method="POST",
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=180) as response:
            return read_result(response, destination, count)
    except HTTPError as error:
        code = error.code
        error.close()
        raise ValueError(f"灵渠返回 HTTP {code}；未重试，请结合服务端用量记录核对。") from None
    except (URLError, OSError):
        raise ValueError("网络或结果保存失败；未重试，是否已生成或计费请核对服务端用量记录。") from None
    except ValueError as error:
        raise ValueError(f"{error} 未重试，请结合服务端用量记录核对。") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        with args.request.open(encoding="utf-8-sig") as file:
            job = json.load(file)
    except (OSError, ValueError):
        print("无法读取请求 JSON；未调用灵渠。", file=sys.stderr)
        return 1
    try:
        result = generate(job, args.output_dir)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
