from __future__ import annotations

import hashlib
import html
import json
import statistics
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .api import Client
from .errors import CliError, invalid


class ReportSession:
    def __init__(self, client: Client, interval: float) -> None:
        self.client = client
        self.interval = interval
        self.last_request = 0.0

    def request_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        remaining = self.interval - (time.monotonic() - self.last_request)
        if remaining > 0:
            time.sleep(remaining)
        self.last_request = time.monotonic()
        return _request_json(self.client, path, params)


def _request_json(client: Client, path: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(client.get(path, params))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CliError("UPSTREAM_ERROR", "报告数据不是有效 JSON", 6) from exc
    if not isinstance(value, dict) or not isinstance(value.get("Data"), dict):
        raise CliError("UPSTREAM_ERROR", "报告数据结构不完整", 6)
    return value


def _collect_outputs(session: ReportSession, start: int, end: int) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    offset = 0
    requests = 0
    while requests < 100:
        envelope = session.request_json(
            "/api/v1/user/contents",
            {
                "ContentType": "all",
                "SortField": "ts",
                "SortOrder": "desc",
                "Offset": offset,
                "Limit": 50,
            },
        )
        requests += 1
        page = envelope["Data"].get("Items") or []
        if not isinstance(page, list):
            raise CliError("UPSTREAM_ERROR", "创作列表结构不完整", 6)
        items.extend(item for item in page if start <= int(item.get("CreatedAt") or 0) < end)
        paging = envelope["Data"].get("Paging") or {}
        if (
            any(int(item.get("CreatedAt") or 0) < start for item in page)
            or not page
            or paging.get("IsEnd") is True
        ):
            break
        try:
            offset = int(paging.get("NextOffset"))
        except (TypeError, ValueError) as exc:
            raise CliError("UPSTREAM_ERROR", "NextOffset 不是有效整数", 6) from exc
    return items, requests


def _collect_recent_inputs(session: ReportSession, start: int, end: int) -> tuple[list[dict[str, Any]], int, bool, int]:
    envelope = session.request_json("/api/v1/user/collections", {"Limit": 50})
    page = envelope["Data"].get("Items") or []
    if not isinstance(page, list):
        raise CliError("UPSTREAM_ERROR", "近期收藏列表结构不完整", 6)
    items = [item for item in page if start <= int(item.get("FavTime") or 0) < end]
    oldest = min((int(item.get("FavTime") or 0) for item in page), default=0)
    return items, 1, len(page) == 50 and oldest >= start, 0


def _merge_input(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    times = [int(value) for value in (existing.get("FavTime"), incoming.get("FavTime")) if int(value or 0) > 0]
    if times:
        existing["FavTime"] = min(times)
    lists: dict[str, dict[str, Any]] = {}
    for item in [*(existing.get("Favlists") or []), *(incoming.get("Favlists") or [])]:
        if isinstance(item, dict):
            lists[str(item.get("UrlToken") or item.get("Title") or len(lists))] = item
    existing["Favlists"] = list(lists.values())


def _collect_full_inputs(
    session: ReportSession,
    start: int,
    end: int,
    max_requests: int,
) -> tuple[list[dict[str, Any]], int, bool, int]:
    lists_envelope = session.request_json("/api/v1/user/favlists", {"Limit": 50})
    requests = 1
    lists = lists_envelope["Data"].get("Items") or []
    if not isinstance(lists, list):
        raise CliError("UPSTREAM_ERROR", "收藏夹列表结构不完整", 6)
    collected: dict[str, dict[str, Any]] = {}
    list_paging = lists_envelope["Data"].get("Paging") or {}
    list_total = int(list_paging.get("Totals") or len(lists))
    truncated = list_paging.get("IsEnd") is False or list_total > len(lists)
    unavailable = 0
    for favlist in lists:
        token = int(favlist.get("UrlToken") or 0)
        if token <= 0:
            continue
        offset = 0
        seen_in_list = 0
        while requests < max_requests:
            envelope = session.request_json(
                "/api/v1/user/favlist_contents",
                {"FavlistUrlToken": token, "Offset": offset, "Limit": 50},
            )
            requests += 1
            page = envelope["Data"].get("Items") or []
            if not isinstance(page, list):
                raise CliError("UPSTREAM_ERROR", "收藏内容结构不完整", 6)
            seen_in_list += len(page)
            for item in page:
                timestamp = int(item.get("FavTime") or 0)
                if not start <= timestamp < end:
                    continue
                key = str(item.get("Url") or f"{item.get('ContentType')}:{item.get('Title')}")
                if key in collected:
                    _merge_input(collected[key], item)
                else:
                    collected[key] = dict(item)
            paging = envelope["Data"].get("Paging") or {}
            if paging.get("IsEnd") is True or not page:
                totals = int(paging.get("Totals") or seen_in_list)
                unavailable += max(0, totals - seen_in_list)
                break
            try:
                offset = int(paging.get("NextOffset"))
            except (TypeError, ValueError) as exc:
                raise CliError("UPSTREAM_ERROR", "NextOffset 不是有效整数", 6) from exc
        else:
            truncated = True
            break
        if requests >= max_requests and favlist is not lists[-1]:
            truncated = True
            break
    return list(collected.values()), requests, truncated, unavailable


def _point(item: dict[str, Any], *, direction: str, tz: ZoneInfo) -> dict[str, Any]:
    timestamp = int(item.get("FavTime") if direction == "input" else item.get("CreatedAt") or 0)
    title = str(item.get("Title") or "无标题")
    likes = int(item.get("LikeCount") or 0)
    comments = int(item.get("CommentCount") or 0)
    favorites = int(item.get("FavoriteCount") or 0)
    favlists = item.get("Favlists") or []
    return {
        "id": hashlib.sha1(f"{direction}:{timestamp}:{title}".encode()).hexdigest()[:12],
        "direction": direction,
        "timestamp": timestamp,
        "year": datetime.fromtimestamp(timestamp, tz).year,
        "date": datetime.fromtimestamp(timestamp, tz).strftime("%Y-%m-%d"),
        "title": title,
        "content_type": str(item.get("ContentType") or "unknown"),
        "likes": likes,
        "comments": comments,
        "favorites": favorites,
        "engagement": likes + comments + favorites,
        "lists": [str(entry.get("Title") or "") for entry in favlists if isinstance(entry, dict)],
        "url": str(item.get("Url") or ""),
    }


def _annual(points: list[dict[str, Any]], years: list[int], current_year: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for year in years:
        inputs = [point for point in points if point["direction"] == "input" and point["year"] == year]
        outputs = [point for point in points if point["direction"] == "output" and point["year"] == year]
        engagements = [point["engagement"] for point in outputs]
        result.append(
            {
                "year": year,
                "partial": year == current_year,
                "inputs": len(inputs),
                "outputs": len(outputs),
                "answers": sum(point["content_type"] == "answer" for point in outputs),
                "pins": sum(point["content_type"] == "pin" for point in outputs),
                "articles": sum(point["content_type"] == "article" for point in outputs),
                "others": sum(point["content_type"] not in {"answer", "pin", "article"} for point in outputs),
                "engagement_total": sum(engagements),
                "engagement_median": round(statistics.median(engagements), 1) if engagements else 0,
            }
        )
    return result


def _safe_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _render_html(data: dict[str, Any]) -> str:
    template = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<title>__TITLE__</title>
<style>
:root { color-scheme:light dark; --bg:light-dark(#f5f2e9,#101419); --fg:light-dark(#182126,#e8eceb); --muted:light-dark(#667076,#9ba7aa); --grid:light-dark(#d7d2c8,#30383d); --input:#169c89; --answer:#e2743f; --pin:#c89620; --article:#4d78b7; --other:#879096; --tip:light-dark(#fffdf7,#1b2227); }
*{box-sizing:border-box} body{margin:0;background:var(--bg);color:var(--fg);font-family:"Songti SC","Noto Serif CJK SC",serif} main{max-width:1120px;margin:auto;padding:26px 22px 22px} header{display:flex;align-items:baseline;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:12px} h1{font-size:clamp(22px,4vw,38px);font-weight:500;margin:0;letter-spacing:.04em}.meta,.legend,.growth{font-family:ui-monospace,SFMono-Regular,monospace;font-size:12px}.meta{color:var(--muted)}.legend{display:flex;flex-wrap:wrap;gap:14px;margin:8px 0}.legend button,.growth button{border:0;background:none;color:var(--fg);padding:4px 0;cursor:pointer}.legend button[aria-pressed=false],.growth button[aria-pressed=false]{opacity:.38}.swatch{display:inline-block;width:9px;height:9px;margin-right:5px}.detail{min-height:42px;border-block:1px solid var(--grid);padding:8px 0;color:var(--muted);font-size:12px;line-height:1.45}.detail strong{color:var(--fg);font-weight:500}#atlas-wrap{position:relative;width:100%}#atlas{width:100%;height:auto;display:block;border-bottom:1px solid var(--grid)}.axis,.period-line{stroke:var(--grid);stroke-width:1}.period-label,.lane-label,.topic-label{fill:var(--muted);font-family:ui-monospace,SFMono-Regular,monospace;font-size:11px}.lane-label{fill:var(--fg);font-size:12px}.node{cursor:pointer;transition:opacity .18s,stroke-width .18s}.node:hover{stroke:var(--fg);stroke-width:2}.node.is-selected{stroke:var(--fg);stroke-width:3}.density{opacity:.08;pointer-events:none}.tooltip{position:absolute;pointer-events:none;max-width:330px;background:var(--tip);border:1px solid var(--grid);padding:9px 11px;font-size:12px;line-height:1.5;opacity:0;transform:translate(8px,-100%)}.tooltip strong{display:block;font-weight:500}.topic-key{display:none;color:var(--muted);font-family:ui-monospace,SFMono-Regular,monospace;font-size:11px;line-height:1.55;padding:8px 0;border-bottom:1px solid var(--grid)}.growth{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;border-bottom:1px solid var(--grid);padding:10px 0}.growth button{text-align:left}.growth strong,.growth span{display:block}.growth strong{font-weight:500;font-size:14px}.growth span{color:var(--muted);margin-top:3px}footer{display:flex;justify-content:space-between;gap:18px;flex-wrap:wrap;color:var(--muted);font-size:12px;margin-top:10px}@media(max-width:600px){main{padding:16px 10px}.topic-label{display:none}.topic-key{display:block}.tooltip{max-width:240px}.growth{grid-template-columns:repeat(2,1fr)}}@media(prefers-reduced-motion:reduce){.node{transition:none}}
</style>
</head>
<body><main>
<header><h1>__TITLE__</h1><div class="meta">收藏输入 __INPUTS__ · 创作输出 __OUTPUTS__</div></header>
<div class="legend" aria-label="图例"><button data-series="input" aria-pressed="true"><span class="swatch" style="background:var(--input);border-radius:50%"></span>收藏输入</button><button data-series="answer" aria-pressed="true"><span class="swatch" style="background:var(--answer);transform:rotate(45deg)"></span>回答</button><button data-series="pin" aria-pressed="true"><span class="swatch" style="background:var(--pin);border-radius:50%"></span>想法</button><button data-series="article" aria-pressed="true"><span class="swatch" style="background:var(--article)"></span>文章</button><button data-series="other" aria-pressed="true"><span class="swatch" style="background:var(--other)"></span>其他创作</button></div>
<div class="detail" id="detail" aria-live="polite">__GROWTH_STATEMENT__</div>
<div id="atlas-wrap"><svg id="atlas" role="img" aria-labelledby="atlas-title atlas-desc"></svg><div class="tooltip" role="tooltip"></div></div>
<div class="topic-key" aria-label="移动端主题顺序">主题层（收藏由上到下，创作由下到上）：__TOPIC_KEY__</div>
<div class="growth" id="growth" aria-label="年度成长对比"></div>
<footer><span>横轴：收藏或发布时间 · 纵向：由 Agent 阅读本人数据后分类</span><span>__COVERAGE__</span></footer>
</main>
<script>
const DATA=__PAYLOAD__;
const svg=document.getElementById('atlas'),tip=document.querySelector('.tooltip'),wrap=document.getElementById('atlas-wrap'),detail=document.getElementById('detail'),growth=document.getElementById('growth');
const NS='http://www.w3.org/2000/svg',colors={input:'var(--input)',answer:'var(--answer)',pin:'var(--pin)',article:'var(--article)',other:'var(--other)'};
const visible={input:true,answer:true,pin:true,article:true,other:true};let focusedYear=null,selectedId=null;
const start=DATA.start,end=DATA.end,topics=DATA.topics;
const hash=s=>{let h=2166136261;for(const c of s){h^=c.charCodeAt(0);h=Math.imul(h,16777619)}return(h>>>0)/4294967295};
const add=(tag,attrs,parent=svg)=>{const e=document.createElementNS(NS,tag);Object.entries(attrs).forEach(([k,v])=>e.setAttribute(k,v));parent.appendChild(e);return e};
const escapeText=s=>s.replaceAll('&','&amp;').replaceAll('<','&lt;');
function showPoint(p){selectedId=p.id;detail.replaceChildren();const strong=document.createElement('strong');strong.textContent=p.title;detail.appendChild(strong);detail.append(document.createTextNode(`${p.date} · ${p.direction==='input'?'收藏'+(p.lists.length?' · '+p.lists.join(' / '):''):p.content_type+' · 赞同 '+p.likes+' / 评论 '+p.comments+' / 收藏 '+p.favorites} · ${p.topic}`));if(p.url.startsWith('https://')){const link=document.createElement('a');link.href=p.url;link.target='_blank';link.rel='noopener';link.textContent=' · 打开原文';detail.appendChild(link)}draw()}
function draw(){
 svg.replaceChildren();const width=Math.max(320,Math.round(svg.getBoundingClientRect().width)),height=570,narrow=width<600,left=narrow?38:82,right=width-24;svg.setAttribute('viewBox',`0 0 ${width} ${height}`);let t=add('title',{id:'atlas-title'});t.textContent='收藏输入与创作输出跨年变化';t=add('desc',{id:'atlas-desc'});t.textContent='横轴为日期，上半区为收藏输入，下半区为回答、想法与文章输出。';const x=value=>left+(value-start)/(end-start)*(right-left);
 for(const annual of DATA.annual){const ts=new Date(`${annual.year}-01-01T00:00:00+08:00`).getTime()/1000,xx=x(ts);add('line',{x1:xx,y1:38,x2:xx,y2:532,class:'period-line'});const label=add('text',{x:xx+4,y:554,class:'period-label'});label.textContent=String(annual.year)+(annual.partial?' YTD':'');if(!narrow){for(const month of [4,7,10]){const q=new Date(`${annual.year}-${String(month).padStart(2,'0')}-01T00:00:00+08:00`).getTime()/1000;add('line',{x1:x(q),y1:48,x2:x(q),y2:528,class:'period-line',opacity:.35})}}}
 add('line',{x1:left-10,y1:285,x2:right+8,y2:285,class:'axis'});let label=add('text',{x:6,y:64,class:'lane-label'});label.textContent='收藏输入 ↑';label=add('text',{x:6,y:516,class:'lane-label'});label.textContent='创作输出 ↓';if(!narrow)topics.forEach((topic,i)=>{const step=190/Math.max(1,topics.length-1),yin=75+i*step,yout=495-i*step;let a=add('text',{x:8,y:yin+4,class:'topic-label'});a.textContent=topic;a=add('text',{x:8,y:yout+4,class:'topic-label'});a.textContent=topic});
 const seriesOf=p=>p.direction==='input'?'input':['answer','pin','article'].includes(p.content_type)?p.content_type:'other';const density={};DATA.points.forEach(p=>{const series=seriesOf(p),key=`${series}:${p.year}`;density[key]=(density[key]||0)+1});Object.entries(density).forEach(([key,count])=>{const [series,year]=key.split(':'),mid=(new Date(`${year}-01-01T00:00:00+08:00`).getTime()/1000+new Date(`${Number(year)+1}-01-01T00:00:00+08:00`).getTime()/1000)/2;const mark=add('circle',{cx:x(mid),cy:series==='input'?184:386,r:Math.min(narrow?30:48,8+count*2),fill:colors[series]||colors.other,class:`density density-series-${series}`});mark.style.opacity=visible[series]&&(!focusedYear||Number(year)===focusedYear)?'.08':'0'});
 const group=add('g',{'aria-label':'知识点'}),step=190/Math.max(1,topics.length-1);DATA.points.forEach(p=>{const ti=Math.max(0,topics.indexOf(p.topic)),j=(hash(p.id)-.5)*24,yy=p.direction==='input'?75+ti*step+j:495-ti*step+j,series=seriesOf(p),r=p.direction==='input'?5:Math.min(14,4+Math.log10(1+p.engagement)*3),xx=x(p.timestamp);let node;if(series==='answer')node=add('rect',{x:xx-r*.72,y:yy-r*.72,width:r*1.44,height:r*1.44,transform:`rotate(45 ${xx} ${yy})`,fill:colors.answer,class:`node series-${series}`},group);else if(series==='article'||series==='other')node=add('rect',{x:xx-r,y:yy-r,width:r*2,height:r*2,fill:colors[series]||colors.other,class:`node series-${series}`},group);else node=add('circle',{cx:xx,cy:yy,r,fill:colors[series]||colors.other,class:`node series-${series}`},group);const inYear=!focusedYear||p.year===focusedYear;node.style.opacity=!visible[series]?'0':inYear?'1':'.08';node.style.pointerEvents=visible[series]&&inYear?'auto':'none';if(p.id===selectedId)node.classList.add('is-selected');node.setAttribute('aria-label',`${p.date} ${p.title}`);node.addEventListener('click',()=>showPoint(p));node.addEventListener('mousemove',ev=>{tip.innerHTML=`<strong>${escapeText(p.title)}</strong>${p.date} · ${escapeText(p.topic)}`;const box=wrap.getBoundingClientRect();tip.style.left=`${ev.clientX-box.left}px`;tip.style.top=`${ev.clientY-box.top}px`;tip.style.opacity=1});node.addEventListener('mouseleave',()=>tip.style.opacity=0)});
}
function renderGrowth(){growth.replaceChildren();DATA.annual.forEach(row=>{const button=document.createElement('button');button.type='button';button.dataset.year=row.year;button.setAttribute('aria-pressed',String(focusedYear===null||focusedYear===row.year));button.innerHTML=`<strong>${row.year}${row.partial?' YTD':''}</strong><span>输入 ${row.inputs} · 输出 ${row.outputs}</span><span>回答 ${row.answers} · 想法 ${row.pins} · 文章 ${row.articles}${row.others?' · 其他 '+row.others:''}</span><span>中位互动 ${row.engagement_median}</span>`;button.addEventListener('click',()=>{focusedYear=focusedYear===row.year?null:row.year;selectedId=null;const note=DATA.year_notes[String(row.year)]||'';detail.innerHTML=focusedYear?`<strong>${row.year}${row.partial?'（截至目前）':''}</strong>总互动 ${row.engagement_total}${note?' · '+escapeText(note):''}`:escapeText(DATA.growth_statement);renderGrowth();draw()});growth.appendChild(button)})}
document.querySelectorAll('.legend button').forEach(button=>button.addEventListener('click',()=>{const series=button.dataset.series;visible[series]=!visible[series];button.setAttribute('aria-pressed',String(visible[series]));draw()}));new ResizeObserver(draw).observe(wrap);renderGrowth();draw();
</script></body></html>"""
    title = (
        f"{data['from_year']}–{data['to_year']} 知识成长星云"
        if data["from_year"] != data["to_year"]
        else f"{data['from_year']} 知识星云"
    )
    input_mode = str(data["input_mode"])
    if input_mode.startswith("收藏夹分页"):
        input_mode = "尽量遍历" + input_mode
    coverage = (
        f"收藏：{input_mode}"
        + ("，达到请求上限，结果截断" if data["input_truncated"] else "")
        + (f"，接口另有 {data['unavailable_inputs']} 条未返回" if data["unavailable_inputs"] else "")
        + "；创作覆盖所选年份"
    )
    return (
        template.replace("__TITLE__", html.escape(title))
        .replace("__INPUTS__", str(data["summary"]["inputs"]))
        .replace("__OUTPUTS__", str(data["summary"]["outputs"]))
        .replace("__COVERAGE__", html.escape(coverage))
        .replace("__TOPIC_KEY__", " · ".join(html.escape(topic) for topic in data["topics"]))
        .replace("__GROWTH_STATEMENT__", html.escape(data["growth_statement"]))
        .replace("__PAYLOAD__", _safe_json(data))
    )


def collect_report_data(
    client: Client,
    *,
    year: int | None,
    from_year: int | None,
    to_year: int | None,
    timezone_name: str,
    output: Path,
    full_input: bool,
    max_input_requests: int,
    request_interval: float,
) -> dict[str, Any]:
    try:
        tz = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise invalid(f"未知时区: {timezone_name}") from exc
    current_year = datetime.now(tz).year
    if year is not None and (from_year is not None or to_year is not None):
        raise invalid("--year 不能与 --from-year 或 --to-year 同时使用")
    selected_to = year if year is not None else (to_year or current_year)
    selected_from = year if year is not None else (from_year or max(2000, selected_to - 2))
    if selected_from < 2000 or selected_to > current_year or selected_from > selected_to:
        raise invalid("年份范围必须在 2000 到当前年份之间，且起始年份不能晚于结束年份")
    if not 1 <= max_input_requests <= 100:
        raise invalid("--max-input-requests 必须在 1 到 100 之间")
    if not 0 <= request_interval <= 10:
        raise invalid("--request-interval 必须在 0 到 10 秒之间")
    start = int(datetime(selected_from, 1, 1, tzinfo=tz).timestamp())
    end = int(datetime(selected_to + 1, 1, 1, tzinfo=tz).timestamp())
    session = ReportSession(client, request_interval)
    outputs, output_requests = _collect_outputs(session, start, end)
    if full_input:
        inputs, input_requests, input_truncated, unavailable = _collect_full_inputs(
            session, start, end, max_input_requests
        )
        input_mode = f"尽量遍历收藏夹分页（最多 {max_input_requests} 次请求）"
    else:
        inputs, input_requests, input_truncated, unavailable = _collect_recent_inputs(session, start, end)
        input_mode = "近期收藏 50 条以内"
    points = [
        *(_point(item, direction="input", tz=tz) for item in inputs),
        *(_point(item, direction="output", tz=tz) for item in outputs),
    ]
    years = list(range(selected_from, selected_to + 1))
    data = {
        "schema_version": 1,
        "from_year": selected_from,
        "to_year": selected_to,
        "timezone": timezone_name,
        "start": start,
        "end": end,
        "points": points,
        "annual": _annual(points, years, current_year),
        "summary": {"inputs": len(inputs), "outputs": len(outputs)},
        "input_mode": input_mode,
        "input_truncated": input_truncated,
        "unavailable_inputs": unavailable,
        "input_complete": full_input and not input_truncated and unavailable == 0,
    }
    destination = output.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "ok": True,
        "report": "dataset",
        "from_year": selected_from,
        "to_year": selected_to,
        "output": str(destination),
        "inputs": len(inputs),
        "outputs": len(outputs),
        "output_requests": output_requests,
        "input_requests": input_requests,
        "input_truncated": input_truncated,
        "unavailable_inputs": unavailable,
        "input_complete": full_input and not input_truncated and unavailable == 0,
    }


def _load_object(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.expanduser().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise invalid(f"无法读取{label}: {exc}") from exc
    if not isinstance(value, dict):
        raise invalid(f"{label}必须是 JSON 对象")
    return value


def render_atlas(data_path: Path, taxonomy_path: Path, output: Path | None) -> dict[str, Any]:
    data = _load_object(data_path, "报告数据")
    taxonomy = _load_object(taxonomy_path, "Agent 分类")
    if data.get("schema_version") != 1 or not isinstance(data.get("points"), list):
        raise invalid("报告数据 schema 不受支持")
    raw_topics = taxonomy.get("topics")
    assignments = taxonomy.get("assignments")
    if not isinstance(raw_topics, list) or not 1 <= len(raw_topics) <= 8:
        raise invalid("Agent 分类 topics 必须包含 1 到 8 个主题")
    topic_names: list[str] = []
    for topic in raw_topics:
        name = topic.get("name") if isinstance(topic, dict) else topic
        if not isinstance(name, str) or not name.strip():
            raise invalid("每个 Agent 主题必须有非空 name")
        topic_names.append(name.strip())
    if len(topic_names) != len(set(topic_names)):
        raise invalid("Agent 主题名称不能重复")
    if not isinstance(assignments, dict):
        raise invalid("Agent 分类 assignments 必须是 point id 到主题名的对象")
    expected_ids = {str(point.get("id")) for point in data["points"] if isinstance(point, dict)}
    missing = sorted(expected_ids - set(assignments))
    unknown_topics = sorted({str(value) for value in assignments.values()} - set(topic_names))
    if missing:
        raise invalid(f"Agent 分类缺少 {len(missing)} 个知识点")
    if unknown_topics:
        raise invalid("Agent 分类引用了未声明主题: " + "、".join(unknown_topics))
    for point in data["points"]:
        point["topic"] = assignments[str(point["id"])]
    year_notes = taxonomy.get("year_notes") or {}
    if not isinstance(year_notes, dict):
        raise invalid("Agent 分类 year_notes 必须是对象")
    growth_statement = taxonomy.get("growth_statement")
    if not isinstance(growth_statement, str) or not growth_statement.strip():
        raise invalid("Agent 分类必须提供 growth_statement")
    data["topics"] = topic_names
    data["year_notes"] = {str(key): str(value) for key, value in year_notes.items()}
    data["growth_statement"] = growth_statement.strip()
    destination = (
        output
        or Path.cwd() / f"knowledge-growth-{data['from_year']}-{data['to_year']}.html"
    ).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(_render_html(data), encoding="utf-8")
    return {
        "ok": True,
        "report": "atlas",
        "from_year": data["from_year"],
        "to_year": data["to_year"],
        "output": str(destination),
        "inputs": data["summary"]["inputs"],
        "outputs": data["summary"]["outputs"],
        "topics": topic_names,
    }
