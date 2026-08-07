from __future__ import annotations

import json

import httpx
import pytest

from zhihu_cli import cli
from zhihu_cli.api import Client, iter_sse
from zhihu_cli.cli import capabilities, duration, normalize_global_args, run_content
from zhihu_cli.credentials import delete, resolve, save, status
from zhihu_cli.errors import CliError


def namespace(**values):
    return type("Args", (), values)()


def test_capabilities_has_all_business_commands() -> None:
    names = {item["name"] for item in capabilities()["commands"]}
    assert names == {
        "search zhihu", "search global", "hot", "answer", "me contents",
        "me followees", "me favorites lists", "me favorites items", "me favorites recent",
        "report collect", "report atlas",
    }


def test_duration() -> None:
    assert duration("250ms") == 0.25
    assert duration("2m") == 120


def test_persistent_flags_can_follow_subcommands() -> None:
    assert normalize_global_args(["hot", "--limit", "2", "--pretty"]) == [
        "--pretty", "hot", "--limit", "2"
    ]


def test_search_request_contract() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, json={"Code": 0, "Data": {"Items": []}})

    with Client("test-secret", transport=httpx.MockTransport(handler)) as client:
        body = run_content(namespace(command="search", search_command="zhihu", query="测试", count=5), client)
    assert json.loads(body)["Code"] == 0
    request = seen["request"]
    assert request.url.params["Query"] == "测试"
    assert request.url.params["Count"] == "5"
    assert request.headers["Authorization"] == "Bearer test-secret"
    assert request.headers["X-Request-Timestamp"].isdigit()


def test_business_auth_error_mapping() -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"Code": 20001, "Message": "bad"}))
    with Client("bad", transport=transport) as client, pytest.raises(CliError) as raised:
        client.get("/api/v1/content/hot_list", {"Limit": 1})
    assert raised.value.code == "AUTH_INVALID"
    assert raised.value.exit_code == 3


def test_sse_text_and_error_detection() -> None:
    request = httpx.Request("POST", "https://example.test")
    response = httpx.Response(
        200,
        request=request,
        text='data: {"choices":[{"delta":{"content":"你好"}}]}\n\ndata: [DONE]\n',
    )
    assert "".join(text for _, text in iter_sse(response)) == "你好"


def test_invalid_range_matches_cli_error() -> None:
    with (
        Client("test", transport=httpx.MockTransport(lambda _: httpx.Response(200, json={}))) as client,
        pytest.raises(CliError) as raised,
    ):
        run_content(namespace(command="hot", limit=0), client)
    assert raised.value.exit_code == 2
    assert raised.value.message == "--limit 必须在 1 到 30 之间"


def test_status_degrades_when_update_server_is_unavailable(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "update_check", lambda _: (_ for _ in ()).throw(CliError("NETWORK_ERROR", "offline", 5)))
    monkeypatch.setattr(cli, "resolve", lambda: type("Credential", (), {"source": "dotenv"})())
    args = cli.parser().parse_args(["status", "--skill-version", "0.2.1", "--min-cli-version", "0.1.0"])
    cli.execute(args)
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True
    assert result["update_check"] == {"error_code": "NETWORK_ERROR", "status": "unavailable"}
    assert result["skill"] == {"current_version": "0.2.1"}


def test_dotenv_credentials_and_environment_priority(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ZHIHU_ACCESS_SECRET", raising=False)
    path = save("dotenv-secret")
    assert path == tmp_path / ".env"
    assert resolve().secret == "dotenv-secret"
    assert resolve().source == "dotenv"
    assert status()["dotenv_configured"] is True
    assert path.stat().st_mode & 0o777 == 0o600

    monkeypatch.setenv("ZHIHU_ACCESS_SECRET", "environment-secret")
    assert resolve().secret == "environment-secret"
    assert resolve().source == "environment"
    assert status()["environment_shadows_dotenv"] is True

    delete()
    monkeypatch.delenv("ZHIHU_ACCESS_SECRET")
    with pytest.raises(CliError) as raised:
        resolve()
    assert raised.value.code == "AUTH_REQUIRED"
