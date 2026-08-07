from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from zhihu_cli.api import Client
from zhihu_cli.report import collect_report_data, render_atlas


def test_generate_atlas_from_api_data(tmp_path) -> None:
    tz = ZoneInfo("Asia/Shanghai")
    created = int(datetime(2026, 6, 1, tzinfo=tz).timestamp())
    favored = int(datetime(2026, 5, 1, tzinfo=tz).timestamp())

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/contents"):
            data = {
                "Code": 0,
                "Data": {
                    "Items": [
                        {
                            "ContentType": "answer",
                            "Title": "开源项目复盘 </script>",
                            "CreatedAt": created,
                            "LikeCount": 10,
                            "CommentCount": 2,
                            "FavoriteCount": 4,
                        }
                    ],
                    "Paging": {"IsEnd": True, "Totals": 1},
                },
            }
        else:
            data = {
                "Code": 0,
                "Data": {
                    "Items": [
                        {
                            "ContentType": "article",
                            "Title": "函数式编程",
                            "FavTime": favored,
                            "Favlists": [{"Title": "稍后看"}],
                        }
                    ]
                },
            }
        return httpx.Response(200, json=data)

    dataset_path = tmp_path / "dataset.json"
    with Client("secret", transport=httpx.MockTransport(handler)) as client:
        result = collect_report_data(
            client,
            year=2026,
            from_year=None,
            to_year=None,
            timezone_name="Asia/Shanghai",
            output=dataset_path,
            full_input=False,
            max_input_requests=20,
            request_interval=0,
        )
    assert result["inputs"] == 1
    assert result["outputs"] == 1
    assert result["input_complete"] is False
    dataset = json.loads(dataset_path.read_text())
    taxonomy_path = tmp_path / "taxonomy.json"
    taxonomy_path.write_text(
        json.dumps(
            {
                "topics": [{"name": "Agent 归纳主题"}],
                "assignments": {point["id"]: "Agent 归纳主题" for point in dataset["points"]},
                "year_notes": {"2026": "开始形成稳定输出。"},
                "growth_statement": "Agent 判断：输入开始转化为持续输出。",
            },
            ensure_ascii=False,
        )
    )
    destination = tmp_path / "atlas.html"
    rendered = render_atlas(dataset_path, taxonomy_path, destination)
    assert rendered["topics"] == ["Agent 归纳主题"]
    html = destination.read_text()
    assert "知识星云" in html
    assert "<\\/script>" in html
    payload = html.split("const DATA=", 1)[1].split(";", 1)[0]
    data = json.loads(payload)
    assert len(data["points"]) == 2
    assert data["annual"][0]["outputs"] == 1
    assert data["growth_statement"].startswith("Agent 判断")
    assert "移动端主题顺序" in html
    assert "主题层（收藏由上到下，创作由下到上）：Agent 归纳主题" in html


def test_full_input_reports_upstream_gaps_as_incomplete(tmp_path) -> None:
    tz = ZoneInfo("Asia/Shanghai")
    favored = int(datetime(2026, 5, 1, tzinfo=tz).timestamp())

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/contents"):
            items = []
            paging = {"IsEnd": True, "Totals": 0}
        elif request.url.path.endswith("/favlists"):
            items = [{"UrlToken": 42, "Title": "测试收藏夹"}]
            paging = {"IsEnd": True, "Totals": 1}
        else:
            items = [
                {
                    "ContentType": "answer",
                    "Title": "可返回的收藏",
                    "FavTime": favored,
                    "Url": "https://www.zhihu.com/answer/1",
                }
            ]
            paging = {"IsEnd": True, "Totals": 2}
        return httpx.Response(200, json={"Code": 0, "Data": {"Items": items, "Paging": paging}})

    dataset_path = tmp_path / "dataset.json"
    with Client("secret", transport=httpx.MockTransport(handler)) as client:
        result = collect_report_data(
            client,
            year=2026,
            from_year=None,
            to_year=None,
            timezone_name="Asia/Shanghai",
            output=dataset_path,
            full_input=True,
            max_input_requests=20,
            request_interval=0,
        )

    assert result["inputs"] == 1
    assert result["input_truncated"] is False
    assert result["unavailable_inputs"] == 1
    assert result["input_complete"] is False
    dataset = json.loads(dataset_path.read_text())
    assert dataset["input_complete"] is False
    assert dataset["input_mode"].startswith("尽量遍历收藏夹分页")
