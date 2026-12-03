"""Local-only model preferences; no credentials or network access."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time


def state_dir():
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "Codex" / "lingqu-imagegen" / "models"
    return Path.home() / ".codex" / "state" / "lingqu-imagegen" / "models"


def current_file():
    thread = os.environ.get("CODEX_THREAD_ID", "").strip()
    if not thread:
        raise ValueError("无法识别当前 Codex 会话，未读取或保存会话模型。")
    key = hashlib.sha256(thread.encode("utf-8")).hexdigest()
    return state_dir() / f"{key}.json"


def valid_model(name):
    return re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", name) is not None


def read_record(path):
    try:
        data = json.loads(path.read_bytes())
        name, chosen_at = data["model"], data["chosen_at_ns"]
        if isinstance(name, str) and valid_model(name) and type(chosen_at) is int:
            return name, chosen_at
    except (FileNotFoundError, ValueError, TypeError, KeyError):
        pass
    return None


def selected_model():
    record = read_record(current_file())
    return record[0] if record else None


def status():
    current = selected_model()
    records = filter(None, (read_record(path) for path in state_dir().glob("*.json")))
    last = max(records, key=lambda row: row[1], default=None)
    return {"current": current, "last": last[0] if last else None}


def select(name):
    if not valid_model(name):
        raise ValueError("模型 ID 格式无效。")
    path = current_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         suffix=".tmp", delete=False) as temp:
            temp_path = Path(temp.name)
            json.dump({"model": name, "chosen_at_ns": time.time_ns()}, temp)
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return {"current": name, "last": name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    select_cmd = commands.add_parser("select")
    select_cmd.add_argument("model")
    args = parser.parse_args()
    try:
        result = status() if args.command == "status" else select(args.model)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
