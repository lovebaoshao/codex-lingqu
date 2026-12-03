"""One request through the Lingqu TokenHub image gateway."""
import argparse
import base64
import binascii
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from uuid import uuid4

from image_download import download_image
from model_state import selected_model
from tokenhub import API_BASE, NoRedirect, describe_http_error, require_key

BASE = API_BASE + "images/"
MAX_RESPONSE = 64 * 1024 * 1024
DOUBAO_MIN_SIDE = 960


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


PIXELS = r"([1-9][0-9]*)"
UNIT = r"(?:\s*(?:像素|px))?"
NUMBER_END = r"(?![0-9]|\.[0-9])"
SIZE_PATTERNS = (
    rf"(?<![0-9.+-]){PIXELS}{UNIT}\s*(?:[x×*∗]|乘(?:以)?)\s*{PIXELS}{NUMBER_END}{UNIT}",
    rf"宽(?:度)?\s*[:=]?\s*{PIXELS}{UNIT}\s*(?:[,，、;；]\s*)?高(?:度)?\s*[:=]?\s*{PIXELS}{NUMBER_END}{UNIT}",
    rf"高(?:度)?\s*[:=]?\s*{PIXELS}{UNIT}\s*(?:[,，、;；]\s*)?宽(?:度)?\s*[:=]?\s*{PIXELS}{NUMBER_END}{UNIT}",
    rf"宽高(?:各|均为|都是|都为)\s*{PIXELS}{NUMBER_END}{UNIT}",
)


def find_sizes(text, *, whole=False):
    text = unicodedata.normalize("NFKC", text).lower().strip().replace(r"\*", "*")
    for index, pattern in enumerate(SIZE_PATTERNS):
        if whole:
            match = re.fullmatch(pattern, text)
            matches = (match,) if match else ()
        else:
            matches = re.finditer(pattern, text)
        for match in matches:
            numbers = match.groups()
            if index == 2:
                numbers = numbers[::-1]
            yield "x".join(numbers if len(numbers) == 2 else numbers * 2)


def explicit_size(job, model):
    if model == "gpt-image-2" and "size" not in job and "size_reply" not in job:
        return None
    value = job.get("size")
    size = next(find_sizes(value, whole=True), None) if isinstance(value, str) else None
    is_doubao = model.startswith("doubao-")
    if size is None:
        example = f"{DOUBAO_MIN_SIDE}×{DOUBAO_MIN_SIDE}" if is_doubao else "500×500"
        raise ValueError(f"请先告诉我输出图片的宽和高，例如 {example} 像素。未调用灵渠。")
    if is_doubao:
        width, height = map(int, size.split("x"))
        if min(width, height) < DOUBAO_MIN_SIDE:
            raise ValueError(f"豆包模型的宽和高都至少要 {DOUBAO_MIN_SIDE} 像素。未调用灵渠。")
    text = required_text(job, "size_reply" if "size_reply" in job else "user_message")
    if size not in find_sizes(text):
        raise ValueError("请求的输出尺寸与用户明确提供的宽高不匹配。未调用灵渠。")
    return size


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
    model = required_text(job, "model")
    fields = {"model": model, "prompt": required_text(job, "prompt"), "n": count}
    size = explicit_size(job, model)
    if size is not None:
        fields["size"] = size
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


def save_image(data, destination):
    suffix, _ = image_type(data)
    path = destination / f"lingqu-{uuid4().hex[:12]}.{suffix}"
    with path.open("xb") as output:
        output.write(data)
    return {"image_file": str(path)}


def download_to_disk(model):
    return model.startswith("doubao-") or model == "linqu-image"


def read_image(item, destination, model):
    if not isinstance(item, dict):
        raise ValueError("图片结果格式无效。")
    encoded = item.get("b64_json")
    if isinstance(encoded, str) and encoded:
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("服务返回的图片编码无效。") from None
        return save_image(data, destination)
    url = item.get("url")
    if isinstance(url, str):
        if download_to_disk(model):
            data = download_image(url, allow_http=model == "linqu-image")
            return save_image(data, destination)
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password:
            return {"image_url": url}
    raise ValueError("响应未提供可用的图片文件或 HTTPS 图片链接。")


def read_result(response, destination, count, model):
    raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("响应超出脚本处理上限。")
    try:
        items = json.loads(raw)["data"]
        if not isinstance(items, list) or not items:
            raise TypeError()
    except (ValueError, UnicodeError, KeyError, TypeError):
        raise ValueError("响应里没有可读取的图片。") from None
    return save_results(items, destination, count, model)


def save_results(items, destination, count, model):
    images = []
    errors = []
    failed_links = []
    for index, item in enumerate(items, 1):
        try:
            images.append({"index": index, **read_image(item, destination, model)})
            continue
        except ValueError as error:
            errors.append({"index": index, "message": str(error)})
        except OSError:
            errors.append({"index": index, "message": "无法保存这张图片。"})
        if download_to_disk(model) and isinstance(item, dict):
            url = item.get("url")
            if isinstance(url, str) and url.startswith(("http://", "https://")):
                failed_links.append(url)
    ticket = None
    if failed_links:
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                    prefix="lingqu-download-", suffix=".json") as file:
                json.dump({"model": model, "urls": failed_links}, file)
                ticket = file.name
        except OSError:
            pass
    if not images:
        reason = "、".join(dict.fromkeys(error["message"] for error in errors))
        recovery = f" 仅重试下载的本机记录：{ticket}" if ticket else ""
        raise ValueError(f"灵渠图片结果未能保存。{reason}{recovery}")
    result = {"requested": count, "returned": len(items), "images": images, "errors": errors}
    if ticket:
        result["download_retry"] = ticket
    return result


def retry_download(ticket, destination):
    with ticket.open(encoding="utf-8") as file:
        saved = json.load(file)
    if not isinstance(saved, dict):
        raise ValueError("图片下载记录无效。")
    model, urls = saved.get("model"), saved.get("urls")
    if not isinstance(model, str) or not download_to_disk(model) or not isinstance(urls, list) or not urls or not all(
        isinstance(url, str) and url.startswith(("http://", "https://")) for url in urls
    ):
        raise ValueError("图片下载记录无效。")
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    return save_results([{"url": url} for url in urls], destination, len(urls), model)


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
    key = require_key()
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
            return read_result(response, destination, count, chosen)
    except HTTPError as error:
        reason = describe_http_error(error, key)
        raise ValueError(f"{reason}；未重试。") from None
    except (URLError, OSError):
        raise ValueError("网络或结果保存失败；未重试，是否已生成或计费请核对服务端用量记录。") from None
    except ValueError as error:
        raise ValueError(f"{error} 未重试，请结合服务端用量记录核对。") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--request", type=Path)
    action.add_argument("--retry-download", type=Path, help="只下载已生成的图片")
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    if args.retry_download is not None:
        try:
            result = retry_download(args.retry_download, args.output_dir)
        except (OSError, ValueError) as error:
            print(str(error), file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=True))
        return 0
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
