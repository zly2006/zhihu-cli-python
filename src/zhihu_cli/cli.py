from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
from pathlib import Path
from typing import Any, NoReturn

import httpx

from . import __version__
from .api import Client, iter_sse
from .credentials import ENV_NAME, delete, resolve, save
from .credentials import status as credential_status
from .errors import CliError, invalid
from .report import collect_report_data, render_atlas

MANIFEST_URL = "https://developer-cdn.zhihu.com/zhihu-cli/releases/stable/manifest.json"
MODELS = ("zhida-fast-1p5", "zhida-thinking-1p5", "zhida-agent")
CONTENT_TYPES = ("all", "answer", "article", "zvideo", "pin", "question")


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise invalid(message)


def emit(value: Any, pretty: bool = False) -> None:
    json.dump(
        value,
        sys.stdout,
        ensure_ascii=False,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
    )
    sys.stdout.write("\n")


def emit_bytes(body: bytes, pretty: bool) -> None:
    if pretty:
        try:
            emit(json.loads(body), True)
            return
        except (ValueError, UnicodeDecodeError):
            pass
    sys.stdout.buffer.write(body)
    if not body.endswith(b"\n"):
        sys.stdout.buffer.write(b"\n")


def duration(value: str) -> float:
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(ms|s|m|h)?", value)
    if not match:
        raise argparse.ArgumentTypeError("无效 duration，例如 10s、120s")
    number = float(match.group(1))
    factor = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, None: 1}[match.group(2)]
    if number <= 0:
        raise argparse.ArgumentTypeError("timeout 必须大于 0")
    return number * factor


def ranged(name: str, value: int, low: int, high: int) -> int:
    if not low <= value <= high:
        raise invalid(f"--{name} 必须在 {low} 到 {high} 之间")
    return value


def nonnegative(name: str, value: int) -> int:
    if value < 0:
        raise invalid(f"--{name} 不能为负数")
    return value


def parser() -> Parser:
    root = Parser(prog="zhihu-cli-python", description="知乎开放平台 Python CLI")
    root.add_argument("--pretty", action="store_true")
    root.add_argument("--timeout", type=duration)
    root.add_argument("--verbose", action="store_true")
    sub = root.add_subparsers(dest="command", required=True)

    sub.add_parser("version")
    sub.add_parser("capabilities")
    sub.add_parser("init")

    auth = sub.add_parser("auth")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)
    auth_set = auth_sub.add_parser("set")
    auth_set.add_argument("secret", nargs="?")
    auth_set.add_argument("--secret-stdin", action="store_true")
    auth_status = auth_sub.add_parser("status")
    auth_status.add_argument("--verify", action="store_true")
    auth_sub.add_parser("logout")

    search = sub.add_parser("search")
    search_sub = search.add_subparsers(dest="search_command", required=True)
    zhihu = search_sub.add_parser("zhihu")
    zhihu.add_argument("--query", required=True)
    zhihu.add_argument("--count", type=int, default=10)
    global_search = search_sub.add_parser("global")
    global_search.add_argument("--query", required=True)
    global_search.add_argument("--count", type=int, default=10)
    global_search.add_argument("--filter", default="")
    global_search.add_argument("--search-db", default="all")

    hot = sub.add_parser("hot")
    hot.add_argument("--limit", type=int, default=30)

    answer = sub.add_parser("answer")
    answer.add_argument("--query", required=True)
    answer.add_argument("--model", default=MODELS[0])
    answer.add_argument("--stream", action="store_true")
    answer.add_argument("--output", choices=("json", "sse", "text"))

    me = sub.add_parser("me")
    me_sub = me.add_subparsers(dest="me_command", required=True)
    contents = me_sub.add_parser("contents")
    contents.add_argument("--type", default="all")
    contents.add_argument("--sort", default="ts")
    contents.add_argument("--order", default="desc")
    contents.add_argument("--offset", type=int, default=0)
    contents.add_argument("--limit", type=int, default=20)
    followees = me_sub.add_parser("followees")
    followees.add_argument("--offset", type=int, default=0)
    followees.add_argument("--limit", type=int, default=20)
    favorites = me_sub.add_parser("favorites")
    fav_sub = favorites.add_subparsers(dest="favorites_command", required=True)
    lists = fav_sub.add_parser("lists")
    lists.add_argument("--limit", type=int, default=20)
    items = fav_sub.add_parser("items")
    items.add_argument("--url-token", type=int, required=True)
    items.add_argument("--offset", type=int, default=0)
    items.add_argument("--limit", type=int, default=20)
    recent = fav_sub.add_parser("recent")
    recent.add_argument("--limit", type=int, default=20)

    status = sub.add_parser("status")
    status.add_argument("--skill-version", default="")
    status.add_argument("--min-cli-version", default="")
    upgrade = sub.add_parser("upgrade")
    group = upgrade.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--rollback", action="store_true")
    upgrade.add_argument("--skill-version", default="")
    report = sub.add_parser("report")
    report_sub = report.add_subparsers(dest="report_command", required=True)
    collect = report_sub.add_parser("collect")
    collect.add_argument("--year", type=int, default=None)
    collect.add_argument("--from-year", type=int, default=None)
    collect.add_argument("--to-year", type=int, default=None)
    collect.add_argument("--timezone", default="Asia/Shanghai")
    collect.add_argument("--output", type=Path, required=True)
    collect.add_argument("--full-input", action="store_true")
    collect.add_argument("--max-input-requests", type=int, default=20)
    collect.add_argument("--request-interval", type=float, default=1.1)
    atlas = report_sub.add_parser("atlas")
    atlas.add_argument("--data", type=Path, required=True)
    atlas.add_argument("--taxonomy", type=Path, required=True)
    atlas.add_argument("--output", type=Path, default=None)
    return root


def normalize_global_args(argv: list[str]) -> list[str]:
    """Cobra accepts persistent flags after subcommands; argparse does not."""
    globals_: list[str] = []
    rest: list[str] = []
    index = 0
    while index < len(argv):
        value = argv[index]
        if value in {"--pretty", "--verbose"}:
            globals_.append(value)
        elif value == "--timeout":
            if index + 1 >= len(argv):
                raise invalid("argument --timeout: expected one argument")
            globals_.extend((value, argv[index + 1]))
            index += 1
        elif value.startswith("--timeout="):
            globals_.append(value)
        else:
            rest.append(value)
        index += 1
    return globals_ + rest


def capabilities() -> dict[str, Any]:
    return {
        "commands": [
            {"count": {"default": 10, "max": 10, "min": 1}, "identity": "platform", "name": "search zhihu", "path": "/api/v1/content/zhihu_search", "stream": False},
            {"count": {"default": 10, "max": 20, "min": 1}, "identity": "platform", "name": "search global", "path": "/api/v1/content/global_search", "search_db": ["all", "realtime", "static"], "stream": False},
            {"identity": "platform", "limit": {"default": 30, "max": 30, "min": 1}, "name": "hot", "path": "/api/v1/content/hot_list", "stream": False},
            {"default_model": MODELS[0], "identity": "platform", "models": list(MODELS), "name": "answer", "outputs": ["json", "sse", "text"], "path": "/v1/chat/completions", "stream": True},
            {"identity": "access_secret_owner", "name": "report collect", "output": "json", "sources": ["me contents", "me favorites recent", "me favorites items"], "stream": False},
            {"identity": "local", "name": "report atlas", "output": "html", "requires": ["report dataset", "agent taxonomy"], "stream": False},
            *[
                {"identity": "access_secret_owner", "limit": {"default": 20, "max": 50, "min": 1}, "name": name, "pagination": pagination, "path": path, "stream": False}
                for name, pagination, path in (
                    ("me contents", "offset", "/api/v1/user/contents"),
                    ("me followees", "offset", "/api/v1/user/followees"),
                    ("me favorites lists", "limit_only", "/api/v1/user/favlists"),
                    ("me favorites items", "offset", "/api/v1/user/favlist_contents"),
                    ("me favorites recent", "none", "/api/v1/user/collections"),
                )
            ],
        ],
        "name": "zhihu-cli-python",
        "platforms": ["any/python>=3.10"],
        "version": __version__,
    }


def fetch_manifest(timeout: float) -> dict[str, Any]:
    try:
        response = httpx.get(MANIFEST_URL, timeout=timeout, follow_redirects=False)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise CliError("NETWORK_ERROR", f"无法读取官方发布 manifest: {exc}", 5) from exc
    if data.get("schema_version") != 1:
        raise CliError("UPSTREAM_ERROR", "不支持的发布 manifest", 6)
    return data


def version_tuple(value: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:[-+].*)?", value)
    if not match:
        raise invalid("版本必须是 SemVer")
    return tuple(map(int, match.groups()))  # type: ignore[return-value]


def update_check(args: argparse.Namespace) -> dict[str, Any]:
    manifest = fetch_manifest(args.timeout or 30)
    latest = manifest["cli"]["latest_version"]
    result: dict[str, Any] = {
        "cli": {"current_version": __version__, "latest_version": latest, "update_available": version_tuple(latest) > version_tuple(__version__)},
        "ok": True,
        "update_check": {"http_status": 200, "status": "verified"},
    }
    if args.skill_version and manifest.get("skill"):
        skill = manifest["skill"]
        result["skill"] = {
            "current_version": args.skill_version,
            "latest_version": skill["latest_version"],
            "min_cli_version": skill["min_cli_version"],
            "sha256": skill["sha256"],
            "size": skill["size"],
            "update_available": version_tuple(skill["latest_version"]) > version_tuple(args.skill_version),
            "url": skill["url"],
        }
    return result


def run_content(args: argparse.Namespace, client: Client) -> bytes:
    if args.command == "search":
        if not args.query.strip():
            raise invalid("--query 不能为空")
        if args.search_command == "zhihu":
            ranged("count", args.count, 1, 10)
            return client.get("/api/v1/content/zhihu_search", {"Query": args.query, "Count": args.count})
        ranged("count", args.count, 1, 20)
        if args.search_db not in {"all", "realtime", "static"}:
            raise invalid("--search-db 只支持 all、realtime、static")
        params = {"Query": args.query, "Count": args.count, "SearchDB": args.search_db}
        if args.filter:
            params["Filter"] = args.filter
        return client.get("/api/v1/content/global_search", params)
    if args.command == "hot":
        ranged("limit", args.limit, 1, 30)
        return client.get("/api/v1/content/hot_list", {"Limit": args.limit})
    if args.me_command == "contents":
        ranged("limit", args.limit, 1, 50)
        nonnegative("offset", args.offset)
        if args.type not in CONTENT_TYPES:
            raise invalid("--type 只支持 all、answer、article、zvideo、pin、question")
        if args.sort not in {"like_count", "ts"}:
            raise invalid("--sort 只支持 like_count、ts")
        if args.order not in {"asc", "desc"}:
            raise invalid("--order 只支持 asc、desc")
        return client.get("/api/v1/user/contents", {"ContentType": args.type, "SortField": args.sort, "SortOrder": args.order, "Offset": args.offset, "Limit": args.limit})
    if args.me_command == "followees":
        ranged("limit", args.limit, 1, 50)
        nonnegative("offset", args.offset)
        return client.get("/api/v1/user/followees", {"Offset": args.offset, "Limit": args.limit})
    ranged("limit", args.limit, 1, 50)
    if args.favorites_command == "lists":
        return client.get("/api/v1/user/favlists", {"Limit": args.limit})
    if args.favorites_command == "recent":
        return client.get("/api/v1/user/collections", {"Limit": args.limit})
    nonnegative("offset", args.offset)
    if args.url_token <= 0:
        raise invalid("--url-token 必须是正 Int64")
    return client.get("/api/v1/user/favlist_contents", {"FavlistUrlToken": args.url_token, "Offset": args.offset, "Limit": args.limit})


def validate_business_args(args: argparse.Namespace) -> None:
    """Validate before resolving credentials, matching the native CLI."""
    if args.command == "search":
        if not args.query.strip():
            raise invalid("--query 不能为空")
        if args.search_command == "zhihu":
            ranged("count", args.count, 1, 10)
        else:
            ranged("count", args.count, 1, 20)
            if args.search_db not in {"all", "realtime", "static"}:
                raise invalid("--search-db 只支持 all、realtime、static")
    elif args.command == "hot":
        ranged("limit", args.limit, 1, 30)
    elif args.command == "answer":
        if not args.query.strip():
            raise invalid("--query 不能为空")
        if args.model not in MODELS:
            raise invalid("不支持的 --model")
        output = args.output or ("sse" if args.stream else "json")
        if args.stream and output not in {"sse", "text"}:
            raise invalid("使用 --stream 时，--output 只支持 sse 或 text")
        if not args.stream and output != "json":
            raise invalid("不使用 --stream 时，--output 只支持 json")
    elif args.command == "me":
        ranged("limit", args.limit, 1, 50)
        if args.me_command in {"contents", "followees"} or (
            args.me_command == "favorites" and args.favorites_command == "items"
        ):
            nonnegative("offset", args.offset)
        if args.me_command == "contents":
            if args.type not in CONTENT_TYPES:
                raise invalid("--type 只支持 all、answer、article、zvideo、pin、question")
            if args.sort not in {"like_count", "ts"}:
                raise invalid("--sort 只支持 like_count、ts")
            if args.order not in {"asc", "desc"}:
                raise invalid("--order 只支持 asc、desc")
        if args.me_command == "favorites" and args.favorites_command == "items" and args.url_token <= 0:
            raise invalid("--url-token 必须是正 Int64")


def execute(args: argparse.Namespace) -> None:
    if args.command == "version":
        emit({"name": "zhihu-cli-python", "version": __version__, "os": platform.system().lower(), "arch": platform.machine()}, args.pretty)
        return
    if args.command == "capabilities":
        emit(capabilities(), args.pretty)
        return
    if args.command == "auth" and args.auth_command == "status" and not args.verify:
        emit(credential_status(), args.pretty)
        return
    if args.command == "auth" and args.auth_command == "logout":
        path = delete()
        emit(
            {
                "ok": True,
                "logged_out": True,
                "dotenv_path": str(path),
                "environment_still_set": bool(os.environ.get(ENV_NAME)),
            },
            args.pretty,
        )
        return
    if args.command == "upgrade":
        result = update_check(args)
        if args.check:
            emit(result, args.pretty)
            return
        raise CliError("UNSUPPORTED_OPERATION", "Python 版只支持 upgrade --check；请通过 uv 更新 Python 包", 8)
    if args.command == "status":
        try:
            check = update_check(args)
        except CliError as exc:
            check = {
                "cli": {"current_version": __version__},
                "ok": True,
                "update_check": {"error_code": exc.code, "status": "unavailable"},
            }
            if args.skill_version:
                check["skill"] = {"current_version": args.skill_version}
        try:
            credential = resolve()
            auth = {"configured": True, "source": credential.source}
        except CliError:
            auth = {"configured": False}
        minimum = args.min_cli_version or "0.0.0"
        compatible = version_tuple(__version__) >= version_tuple(minimum)
        result = {
            "auth": auth,
            "cli": {**check["cli"], "binary_path": str(Path(sys.argv[0]).resolve()), "compatible": compatible, "min_required_version": minimum},
            "installed": True,
            "next_action": "ready" if compatible and auth["configured"] else "request_access_secret" if compatible else "upgrade_cli",
            "ok": True,
            "update_check": check["update_check"],
        }
        if "skill" in check:
            result["skill"] = check["skill"]
        emit(result, args.pretty)
        return
    if args.command == "report" and args.report_command == "atlas":
        emit(render_atlas(args.data, args.taxonomy, args.output), args.pretty)
        return
    if args.command == "auth" and args.auth_command == "set":
        if args.secret_stdin and args.secret is not None:
            raise invalid("Access Secret 参数与 --secret-stdin 不能同时使用")
        secret = sys.stdin.read().strip() if args.secret_stdin else (args.secret or "").strip()
        if not secret:
            raise invalid("Access Secret 不能为空")
        with Client(secret, args.timeout or 30, verbose=args.verbose) as client:
            client.get("/api/v1/user/contents", {"ContentType": "all", "Limit": 1, "Offset": 0})
        path = save(secret)
        if os.environ.get(ENV_NAME) and os.environ[ENV_NAME] != secret:
            raise CliError("ENV_SHADOWS_DOTENV", f"{ENV_NAME} 正在覆盖刚写入 .env 的凭证", 3)
        emit({"ok": True, "saved": True, "source": "dotenv", "dotenv_path": str(path)}, args.pretty)
        return

    validate_business_args(args)
    credential = resolve()
    timeout = args.timeout or (120 if args.command == "answer" else 30)
    with Client(credential.secret, timeout, verbose=args.verbose) as client:
        if args.command == "init" or (args.command == "auth" and args.auth_command == "status"):
            client.get("/api/v1/user/contents", {"ContentType": "all", "Limit": 1, "Offset": 0})
            result = credential_status()
            result["verification"] = "verified"
            emit(result, args.pretty)
            return
        if args.command == "answer":
            if not args.query.strip():
                raise invalid("--query 不能为空")
            if args.model not in MODELS:
                raise invalid("不支持的 --model")
            output = args.output or ("sse" if args.stream else "json")
            if args.stream and output not in {"sse", "text"}:
                raise invalid("使用 --stream 时，--output 只支持 sse 或 text")
            if not args.stream and output != "json":
                raise invalid("不使用 --stream 时，--output 只支持 json")
            response = client.answer(args.query, args.model, args.stream)
            if not args.stream:
                emit_bytes(response.content, args.pretty)
                return
            for raw, text in iter_sse(response):
                sys.stdout.write(text if output == "text" else raw)
                sys.stdout.flush()
            if output == "text":
                sys.stdout.write("\n")
            return
        if args.command == "report" and args.report_command == "collect":
            result = collect_report_data(
                client,
                year=args.year,
                from_year=args.from_year,
                to_year=args.to_year,
                timezone_name=args.timezone,
                output=args.output,
                full_input=args.full_input,
                max_input_requests=args.max_input_requests,
                request_interval=args.request_interval,
            )
            emit(result, args.pretty)
            return
        emit_bytes(run_content(args, client), args.pretty)


def main(argv: list[str] | None = None) -> int:
    try:
        raw_args = list(sys.argv[1:] if argv is None else argv)
        args = parser().parse_args(normalize_global_args(raw_args))
        execute(args)
        return 0
    except CliError as exc:
        emit(exc.payload(), False)
        return exc.exit_code
    except KeyboardInterrupt:
        emit(CliError("INTERRUPTED", "操作已取消", 5).payload(), False)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
