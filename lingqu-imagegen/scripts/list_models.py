"""List TokenHub models visible to the configured token and verified for images."""
import argparse
from contextlib import contextmanager
from datetime import date
import errno
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from model_state import state_dir, status, valid_model
from tokenhub import API_BASE, NoRedirect, describe_http_error, require_key

MAX_RESPONSE = 4 * 1024 * 1024
IMAGE_TYPES = {"image-generation", "image-edit"}
CATALOG = Path(__file__).resolve().parent.parent / "references" / "models.md"


def snapshot():
    return set(re.findall(r"(?m)^\|\s*\x60([A-Za-z0-9][A-Za-z0-9._:/-]*)\x60\s*\|", CATALOG.read_text(encoding="utf-8")))


def fetch_models(key):
    request = Request(API_BASE + "models", headers={
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
    }, method="GET")
    try:
        with build_opener(NoRedirect()).open(request, timeout=25) as response:
            raw = response.read(MAX_RESPONSE + 1)
    except HTTPError as error:
        raise ValueError(describe_http_error(error, key)) from None
    except (URLError, OSError):
        raise ValueError("未能联网查询灵渠令牌的模型列表。") from None
    if len(raw) > MAX_RESPONSE:
        raise ValueError("灵渠模型列表超过读取上限。")
    try:
        rows = json.loads(raw)["data"]
        if not isinstance(rows, list):
            raise TypeError()
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise ValueError("灵渠模型列表没有返回有效的 data 数组。") from None

    visible = set()
    images = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        model = row.get("id")
        if not isinstance(model, str) or not valid_model(model):
            continue
        visible.add(model)
        types = row.get("supported_endpoint_types")
        if isinstance(types, list) and any(isinstance(item, str) and item in IMAGE_TYPES for item in types):
            images.add(model)
    return {"visible_ids": sorted(visible), "reported_image_ids": sorted(images)}


@contextmanager
def lock_cache(path):
    # The OS releases the lock if a process stops while refreshing the cache.
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 35
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise ValueError("另一个会话正在更新今日模型列表，请稍后再查看。") from None
                    time.sleep(0.15)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def read_cache(path):
    try:
        record = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    except (ValueError, UnicodeError):
        raise ValueError("本机模型缓存无法读取。") from None
    if not isinstance(record, dict):
        raise ValueError("本机模型缓存格式无效。")
    return record


def write_cache(path, record):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump(record, file, ensure_ascii=True)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def visible_image_models(image_ids):
    key = require_key()
    token_id = hashlib.sha256(key.encode("utf-8")).hexdigest()
    cache_dir = state_dir().parent / "model-list"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / f"{token_id}.json"
    with lock_cache(cache.with_suffix(".lock")):
        today = date.today().isoformat()
        record = read_cache(cache)
        source = "cache"
        if record.get("attempted_date") != today:
            record.update(attempted_date=today, refresh_error="今天的首次模型列表查询未完成。")
            write_cache(cache, record)
            try:
                models = fetch_models(key)
            except ValueError as error:
                record["refresh_error"] = str(error)
            else:
                record.update(models=models, list_date=today, refresh_error=None)
                source = "api"
            write_cache(cache, record)
        models = record.get("models")
        if models is None:
            raise ValueError(record.get("refresh_error") or "今天没有可用的模型列表。")
        if not isinstance(models, dict) or not all(
            isinstance(models.get(field), list)
            and all(isinstance(model, str) and valid_model(model) for model in models[field])
            for field in ("visible_ids", "reported_image_ids")
        ):
            raise ValueError("本机缓存中的模型列表格式无效。")
        visible = set(models["visible_ids"])
        images = visible & (image_ids | set(models["reported_image_ids"]))
        result = {
            "image_models": sorted(images),
            "total_visible_models": len(visible),
            "source": source,
            "list_date": record["list_date"],
        }
        if record["list_date"] != today:
            result["source"] = "stale_cache"
            result["refresh_error"] = record.get("refresh_error")
        return result


def model_view(selection, custom_ids=None):
    state = status() if selection else {}
    if selection == "prepare" and state["current"]:
        return state
    try:
        image_ids = set(custom_ids) if custom_ids else snapshot()
        if not image_ids:
            raise ValueError("没有可用的图像目录；请先核对模型广场。")
        return {**state, **visible_image_models(image_ids)}
    except (OSError, ValueError) as error:
        if not selection:
            raise
        return {**state, "list_error": str(error)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", choices=("prepare", "switch"),
                        help="同时读取会话模型。prepare 只在未选模型时列出候选。")
    parser.add_argument("--image-model", action="append",
                        help="图像分类中已核对的模型 ID，可重复；省略时使用目录快照。")
    args = parser.parse_args()
    try:
        print(json.dumps(model_view(args.selection, args.image_model), ensure_ascii=True))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
