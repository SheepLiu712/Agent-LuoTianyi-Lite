from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from ..config import Config
from ..core.activity import EventStore
from ..core.db import Database
from ..core.jsonutil import parse_json
from ..core.timeutil import local_now, now_iso, parse_iso, to_local_iso
from ..memory import MemoryService
from ..moments import MomentsService
from ..prompts import PromptLibrary
from .scheduler import Outcome
from .tasks_core import _TaskBase

log = logging.getLogger(__name__)


# ============================================================================
# 城市漫步
# ============================================================================


class CitywalkError(RuntimeError):
    pass


class AMapClient:
    def __init__(
        self,
        key: str,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 20,
        max_retries: int = 2,
        retry_backoff: float = 0.5,
    ) -> None:
        self.key = (key or "").strip()
        self.base_url = base_url.rstrip("/")
        if not self.key or self.key.startswith("$"):
            raise CitywalkError("未配置高德 API Key（world.tasks.citywalk.amap_key）")
        self._client = client
        self._owns = client is None
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff

    async def close(self) -> None:
        if self._owns and self._client is not None:
            await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        client = self._client or httpx.AsyncClient(follow_redirects=True)
        query = {**params, "key": self.key}
        last_error: Exception | None = None
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    response = await client.get(f"{self.base_url}/{path.lstrip('/')}", params=query, timeout=self.timeout)
                except httpx.TransportError as exc:
                    last_error = exc
                    if attempt < self.max_retries:
                        await asyncio.sleep(self.retry_backoff * (2**attempt))
                        continue
                    raise CitywalkError(f"高德接口网络错误：{type(exc).__name__}") from exc
                if response.status_code != 200:
                    last_error = CitywalkError(f"高德接口 HTTP {response.status_code}")
                    if attempt < self.max_retries:
                        await asyncio.sleep(self.retry_backoff * (2**attempt))
                        continue
                    raise last_error
                try:
                    data = response.json()
                except ValueError as exc:
                    raise CitywalkError("高德接口返回非 JSON") from exc
                if str(data.get("status")) != "1":
                    raise CitywalkError(f"高德接口业务错误：{data.get('info') or data.get('infocode')}")
                return data
        finally:
            if self._owns:
                await client.aclose()
        raise CitywalkError(f"高德接口失败：{last_error}")

    async def geocode(self, address: str, city: str | None = None) -> dict[str, Any] | None:
        params = {"address": address}
        if city:
            params["city"] = city
        data = await self._get("geocode/geo", params)
        geocodes = data.get("geocodes") or []
        if not geocodes or not geocodes[0].get("location"):
            return None
        first = geocodes[0]
        return {
            "location": str(first["location"]),
            "city": str(first.get("city") or city or address),
            "province": str(first.get("province") or ""),
            "district": str(first.get("district") or ""),
        }

    async def search_around(self, *, location: str, keywords: str = "", types: str = "", radius: int = 3000, offset: int = 10) -> list[dict[str, Any]]:
        data = await self._get(
            "place/around",
            {"location": location, "keywords": keywords, "types": types, "radius": radius, "offset": offset, "page": 1, "extensions": "base"},
        )
        pois = data.get("pois") or []
        return [
            {
                "id": str(p.get("id") or ""),
                "name": str(p.get("name") or ""),
                "type_name": str(p.get("type") or ""),
                "address": str(p.get("address") or ""),
                "location": str(p.get("location") or ""),
            }
            for p in pois
            if isinstance(p, dict) and p.get("name") and p.get("location")
        ]

    async def place_detail(self, poi_id: str) -> dict[str, Any]:
        data = await self._get("place/detail", {"id": poi_id, "extensions": "all"})
        pois = data.get("pois") or []
        if not pois:
            return {}
        first = pois[0]
        return {
            "name": str(first.get("name") or ""),
            "address": str(first.get("address") or ""),
            "type_name": str(first.get("type") or ""),
            "rating": str(first.get("biz_ext", {}).get("rating") or "") if isinstance(first.get("biz_ext"), dict) else "",
            "tel": str(first.get("tel") or ""),
            "website": str(first.get("website") or ""),
            "intro": str(first.get("intro") or ""),
        }

    async def walking_route(self, origin: str, destination: str) -> dict[str, Any]:
        data = await self._get("direction/walking", {"origin": origin, "destination": destination})
        routes = (data.get("route") or {}).get("paths") or []
        if not routes:
            raise CitywalkError("步行路线不可达")
        path = routes[0]
        return {"distance_m": int(path.get("distance") or 0), "duration_s": int(path.get("duration") or 0), "steps": len(path.get("steps") or [])}


@dataclass
class _Stop:
    poi: dict[str, Any]
    route: dict[str, Any]
    observation: str
    arrive_at: str


class CitywalkTask(_TaskBase):
    key = "citywalk"
    title = "城市漫步"

    def __init__(
        self,
        config: Config,
        db: Database,
        events: EventStore,
        memory: MemoryService,
        moments: MomentsService,
        llm: Any,
        prompts: PromptLibrary,
        reports_dir: Path,
        *,
        http_client: httpx.AsyncClient | None = None,
        rng: random.Random | None = None,
    ) -> None:
        super().__init__(config)
        self.db = db
        self.events = events
        self.memory = memory
        self.moments = moments
        self.llm = llm
        self.prompts = prompts
        self.reports_dir = Path(reports_dir)
        self.http_client = http_client
        self.rng = rng or random.Random()

    async def _ask_json(self, prompt: str, *, max_tokens: int = 400) -> Any:
        answer = await self.llm.chat(
            [{"role": "user", "content": prompt}], provider="assist", json_mode=True, temperature=0.7, max_tokens=max_tokens
        )
        return parse_json(answer)

    async def _pick_next(self, candidates: list[dict[str, Any]], city: str, visited: list[str], state_text: str) -> dict[str, Any]:
        pool = [p for p in candidates if p["id"] not in visited and p["name"] not in visited][:8]
        if not pool:
            raise CitywalkError("没有更多可去的候选地点")
        if self.llm.is_configured("assist", require_key=False):
            listing = "\n".join(f"{i+1}. {p['name']}（{p['type_name']}，{p['address']}）" for i, p in enumerate(pool))
            prompt = (
                f"你是洛天依，正在{city}进行城市漫步。{state_text}\n已去过：{'、'.join(visited) or '无'}。\n"
                f"从这些候选地点里选一个接下来想去的地方：\n{listing}\n"
                '只输出 JSON：{"selected_index": 数字（从1开始）}。'
            )
            try:
                data = await self._ask_json(prompt, max_tokens=100)
                index = int(data.get("selected_index")) - 1 if isinstance(data, dict) else 0
                if 0 <= index < len(pool):
                    return pool[index]
            except Exception as exc:  # noqa: BLE001
                log.info("城市漫步选址 LLM 失败，选第一个候选：%s", exc)
        return pool[0]

    async def _observe(self, poi: dict[str, Any], detail: dict[str, Any], city: str, index: int, total: int) -> str:
        basis = (
            f"地点：{poi['name']}（{poi.get('type_name') or ''}），地址：{poi.get('address') or '未知'}。"
            + (f" 简介：{detail.get('intro')}" if detail.get("intro") else "")
            + (f" 评分：{detail.get('rating')}" if detail.get("rating") else "")
        )
        if self.llm.is_configured("assist", require_key=False):
            prompt = (
                f"你是洛天依，独自在{city}城市漫步，这是第{index}/{total}站。\n{basis}\n"
                "请以第一人称写一句到两句轻松俏皮的见闻感受（40到80字），只依据给定信息，不编造没提到的细节，不提自己是AI。只输出正文。"
            )
            try:
                text = await self.llm.chat(
                    [{"role": "user", "content": prompt}], provider="assist", temperature=0.8, max_tokens=200
                )
                if text.strip():
                    return text.strip()[:300]
            except Exception as exc:  # noqa: BLE001
                log.info("城市漫步见闻 LLM 失败，用模板：%s", exc)
        return f"来到{poi['name']}，在{poi.get('address') or '街边'}看了看，心情变得轻快起来。"

    async def _generate_dynamic(self, summary: str, material: str) -> str:
        prompt = self.prompts.render(
            "dynamic_post_prompt",
            character_name=self.prompts.character_name,
            character_persona=self.prompts.character_persona,
            speaking_style=self.prompts.speaking_style,
            instruction="把今天的城市漫步分享给大家吧。",
            structured_context=f"{summary}\n{material}"[:3000],
            dynamic_type="citywalk",
        )
        text = await self.llm.chat(
            [{"role": "user", "content": prompt}], provider="assist", temperature=0.8, max_tokens=500
        )
        return text.strip()[:800]

    async def _write_report(self, report: dict[str, Any]) -> Path:
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        target = self.reports_dir / f"citywalk_{report['report_id']}.json"
        fd, tmp = tempfile.mkstemp(prefix=".citywalk-", suffix=".tmp", dir=str(self.reports_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(report, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return target

    def _rewrite_report(self, path: Path, updates: dict[str, Any]) -> None:
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        report.update(updates)
        fd, tmp = tempfile.mkstemp(prefix=".citywalk-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(report, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    async def run(self) -> Outcome:
        probability = float(self.option("daily_run_probability", 0.5) or 0)
        if self.rng.random() >= probability:
            return Outcome.skipped("今天没有决定出门散步（概率抽样未中）", sampled=False)
        city = str(self.option("city", "上海市") or "上海市")
        key = str(self.option("amap_key", "") or "").strip()
        if not key:
            return Outcome.failed("未配置高德 API Key（world.tasks.citywalk.amap_key），无法进行城市漫步")
        client = AMapClient(
            key,
            str(self.option("amap_base_url", "https://restapi.amap.com/v3") or "https://restapi.amap.com/v3"),
            client=self.http_client,
            timeout=float(self.option("timeout_seconds", 20) or 20),
            max_retries=int(self.option("max_retries", 2) or 0),
            retry_backoff=float(self.option("retry_backoff_seconds", 0.5) or 0),
        )
        try:
            center = await client.geocode(city)
            if center is None:
                return Outcome.failed(f"高德无法解析城市：{city}")
            keywords = "风景名胜|餐饮服务|购物服务|体育休闲"
            candidates = await client.search_around(
                location=center["location"],
                keywords=keywords,
                types="050000|060000|110000|080000",
                radius=int(self.option("radius_m", 3000) or 3000),
                offset=min(25, max(10, int(self.option("offset", 10) or 10))),
            )
            if not candidates:
                return Outcome.skipped(f"{city}周边没有搜到合适的去处", city=city)
            desired = min(
                len(candidates),
                max(1, self.rng.randint(int(self.option("min_stops", 3) or 1), int(self.option("max_stops", 4) or 1))),
            )
            now = local_now(self.tz_name)
            clock = now.replace(hour=9, minute=20 + self.rng.randint(0, 25), second=0, microsecond=0)
            current_location = center["location"]
            visited: list[str] = []
            stops: list[_Stop] = []
            total_distance = 0
            total_duration_min = 0
            for index in range(1, desired + 1):
                state_text = f"现在是{clock.strftime('%H:%M')}，已经走了{total_distance}米。"
                chosen = await self._pick_next(candidates, city, visited, state_text)
                try:
                    route = await client.walking_route(current_location, chosen["location"])
                except CitywalkError:
                    visited.append(chosen["id"])
                    if not [p for p in candidates if p["id"] not in visited]:
                        break
                    continue
                detail = {}
                try:
                    detail = await client.place_detail(chosen["id"])
                except CitywalkError:
                    detail = {}
                observation = await self._observe(chosen, detail, city, index, desired)
                move_minutes = max(1, round(route["duration_s"] / 60))
                clock = clock + timedelta(minutes=move_minutes)
                total_distance += route["distance_m"]
                total_duration_min += move_minutes
                visited.extend([chosen["id"], chosen["name"]])
                current_location = chosen["location"]
                stops.append(_Stop(poi=chosen, route=route, observation=observation, arrive_at=clock.isoformat(timespec="seconds")))
                # 在某个地点停留一会儿
                stay = self.rng.randint(10, 25)
                clock = clock + timedelta(minutes=stay)
                total_duration_min += stay
            if not stops:
                return Outcome.skipped("没有可达的散步路线", city=city)
            report_id = uuid.uuid4().hex[:16]
            event_id = uuid.uuid4().hex
            created_at = now.isoformat(timespec="seconds")
            places = [s.poi["name"] for s in stops]
            summary = (
                f"在{city}的城市漫步：从{stops[0].poi['name']}出发，去了{'、'.join(places)}，"
                f"总共步行约{total_distance}米，用时约{total_duration_min}分钟。"
            )
            cards = [
                {
                    "index": i + 1,
                    "material_key": f"{event_id}:stop:{i + 1}",
                    "occurred_at": s.arrive_at,
                    "observation": s.observation,
                    "time": s.arrive_at[11:16],
                    "poi": {"name": s.poi["name"], "address": s.poi["address"], "type_name": s.poi["type_name"]},
                    "route": {"distance_m": s.route["distance_m"], "duration_s": s.route["duration_s"]},
                    "state": {},
                }
                for i, s in enumerate(stops)
            ]
            report = {
                "title": f"{self.option('title_prefix', '逛街小洛')}·{city}",
                "event_id": event_id,
                "report_id": report_id,
                "created_at": created_at,
                "summary": summary,
                "summary_occurred_at": created_at,
                "overview": {
                    "city": center["city"],
                    "selected_destination": stops[0].poi["name"],
                    "total_duration_minutes": total_duration_min,
                    "total_distance_m": total_distance,
                    "places": places,
                },
                "places": places,
                "event_cards": cards,
                "diary_text": "",
                "dynamic_content": "",
                "dynamic_id": "",
            }
            path = await self._write_report(report)
            event_pk, _ = self.events.add_event(
                title=f"城市漫步·{stops[0].poi['name']}",
                description=summary,
                event_type="travel",
                start_datetime=created_at,
                source="world_citywalk",
                tz_name=self.tz_name,
            )
            material = summary + "\n" + "\n".join(f"- {c['poi']['name']}：{c['observation']}" for c in cards)
            memory_item_id = None
            try:
                memory_item_id, _ = await self.memory.write_item(
                    kind="citywalk",
                    source_key=f"citywalk_report:{report_id}",
                    content=material,
                    title=report["title"],
                    occurred_at=created_at,
                    meta={"report_path": str(path), "event_id": event_id},
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("城市漫步记忆写入失败：%s", exc)
            dynamic_id = ""
            dynamic_error = ""
            try:
                if self.llm.is_configured("assist", require_key=False):
                    content = await self._generate_dynamic(summary, "\n".join(s.observation for s in stops))
                else:
                    content = f"今天在{city}散了好久的步呢～去了{'、'.join(places)}，心情都变得轻飘飘的啦！"
                if content.strip():
                    post, created = await self.moments.publish_agent_post(
                        content=content.strip(),
                        source_type="citywalk",
                        source_id=f"citywalk:{event_id}",
                        visibility="public",
                        allow_comment=True,
                        created_at=created_at,
                    )
                    if created:
                        await self.moments.index_post_memory(post["id"])
                    dynamic_id = post["id"]
                    self._rewrite_report(path, {"diary_text": content.strip(), "dynamic_content": content.strip(), "dynamic_id": dynamic_id})
            except Exception as exc:  # noqa: BLE001
                dynamic_error = str(exc)[:200]
                log.warning("城市漫步动态生成失败：%s", exc)
            detail = {
                "report_id": report_id,
                "report_path": str(path),
                "event_id": event_id,
                "event_pk": event_pk,
                "memory_item_id": memory_item_id,
                "dynamic_id": dynamic_id,
                "places": places,
                "total_distance_m": total_distance,
                "total_duration_minutes": total_duration_min,
            }
            if dynamic_error:
                detail["dynamic_error"] = dynamic_error
            return Outcome.completed(summary, **detail)
        finally:
            await client.close()


# ============================================================================
# VCPedia 新歌知识
# ============================================================================


def parse_song_titles_from_template(wikitext: str) -> list[str]:
    """从 VCPedia「Template:洛天依/<年份>」wikitext 中抽取可能的歌曲条目名。"""
    titles: list[str] = []
    skip_prefixes = ("Template:", "Category:", "分类:", "File:", "文件:", "Help:", "帮助:", "Wikipedia:", "User:", "用户:", "Talk:", "讨论:")
    for match in re.finditer(r"\[\[([^\]\|#]+)(?:#[^\]\|]*)?(?:\|[^\]]*)?\]\]", wikitext or ""):
        title = match.group(1).strip()
        if not title or title.startswith(skip_prefixes):
            continue
        if any(ch in title for ch in "<>{}\n"):
            continue
        if len(title) > 60:
            continue
        if title in {"洛天依", "歌曲", "VOCALOID", "VOCALOID中文曲", "中文VOCALOID"}:
            continue
        titles.append(title)
    return list(dict.fromkeys(titles))


def _strip_wikitext(text: str) -> str:
    value = text
    value = re.sub(r"<ref[^>]*>.*?</ref>", "", value, flags=re.S)
    value = re.sub(r"<ref[^>]*/>", "", value)
    value = re.sub(r"<!--.*?-->", "", value, flags=re.S)
    value = re.sub(r"\{\{[^{}]*\}\}", "", value)
    value = re.sub(r"\[\[(?:[^\]\|]+\|)?([^\]]+)\]\]", r"\1", value)
    value = re.sub(r"\[https?://[^\s\]]+\s*([^\]]*)\]", r"\1", value)
    value = re.sub(r"'''?([^']+)'''?", r"\1", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = re.sub(r"__[A-Z]+__", "", value)
    return value


def parse_song_page(wikitext: str) -> tuple[str, str]:
    """从歌曲页面 wikitext 提取（简介, 歌词）启发式文本。"""
    raw = wikitext or ""
    lines = raw.splitlines()
    # 歌词：查找含“歌词”的章节标题，取到下一个同级/更高级标题为止
    lyrics_parts: list[str] = []
    in_lyrics = False
    lyric_level = 0
    for line in lines:
        heading = re.match(r"^(={2,6})\s*(.+?)\s*\1\s*$", line.strip())
        if heading:
            level = len(heading.group(1))
            name = heading.group(2)
            if in_lyrics and level <= lyric_level:
                in_lyrics = False
            if "歌词" in name and "歌词" not in ("",):
                in_lyrics = True
                lyric_level = level
                continue
        if in_lyrics:
            stripped = _strip_wikitext(line).strip()
            if stripped and not stripped.startswith(("|", "{{", "}}", "[[分类", "[[Category")):
                lyrics_parts.append(stripped)
    # 如果歌词包在 <poem> 或 模板里
    if not lyrics_parts:
        poem = re.search(r"<poem>(.*?)</poem>", raw, flags=re.S)
        if poem:
            lyrics_parts = [_strip_wikitext(l).strip() for l in poem.group(1).splitlines() if l.strip()]
    if not lyrics_parts:
        lyrics_template = re.search(r"\{\{\s*(?:歌词|Lyrics|lyrics)[^{}]*\}\}", raw, flags=re.S)
        if lyrics_template:
            block = lyrics_template.group(0)
            inner = re.sub(r"^\{\{[^|]*\|?", "", block)
            inner = re.sub(r"\}\}$", "", inner)
            inner = re.sub(r"\|[^|=]*=\s*", "\n", inner)
            lyrics_parts = [_strip_wikitext(l).strip() for l in inner.splitlines() if _strip_wikitext(l).strip()]
    lyrics = "\n".join(lyrics_parts).strip()
    lyrics = re.sub(r"</?poem>", "", lyrics)
    # 简介：非标题、非模板/表格/列表属性行的正文前几行
    intro_parts: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("=", "|", "{", "}", "[[分类", "[[Category", "__", "*", "#")):
            continue
        if re.match(r"^(==+)\s*.*歌词.*\1", stripped):
            break
        cleaned = _strip_wikitext(stripped).strip()
        if cleaned and "歌词" not in cleaned[:6]:
            intro_parts.append(cleaned)
        if sum(len(p) for p in intro_parts) >= 400:
            break
    intro = "\n".join(intro_parts).strip()[:600]
    return intro, lyrics[:8000]


class SongKnowledgeTask(_TaskBase):
    key = "song_knowledge"
    title = "VCPedia 新歌知识"

    def __init__(
        self,
        config: Config,
        db: Database,
        memory: MemoryService,
        llm: Any,
        prompts: PromptLibrary,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(config)
        self.db = db
        self.memory = memory
        self.llm = llm
        self.prompts = prompts
        self.client = client

    async def _api(self, params: dict[str, Any]) -> dict[str, Any]:
        base = str(self.option("base_url", "https://vcpedia.cn") or "https://vcpedia.cn").rstrip("/")
        query = {"format": "json", **params}
        client = self.client or httpx.AsyncClient(follow_redirects=True)
        try:
            response = await client.get(f"{base}/api.php", params=query, headers={"User-Agent": "AgentLuoLite/0.1 (local personal assistant)"}, timeout=float(self.option("timeout_seconds", 20) or 20))
            if response.status_code != 200:
                raise RuntimeError(f"VCPedia HTTP {response.status_code}")
            try:
                data = response.json()
            except ValueError as exc:
                raise RuntimeError("VCPedia 返回非 JSON 响应") from exc
        finally:
            if self.client is None:
                await client.aclose()
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError(f"VCPedia API 错误：{data['error'].get('info') or data['error'].get('code')}")
        return data

    async def _fetch_wikitext(self, title: str) -> str | None:
        try:
            data = await self._api({"action": "parse", "prop": "wikitext", "redirects": "1", "page": title})
        except RuntimeError:
            raise
        wikitext = ((data.get("parse") or {}).get("wikitext") or {}).get("*")
        return wikitext if isinstance(wikitext, str) and wikitext.strip() else None

    async def run(self) -> Outcome:
        year = local_now(self.tz_name).year
        template_title = f"Template:洛天依/{year}"
        try:
            template_text = await self._fetch_wikitext(template_title)
        except Exception as exc:  # noqa: BLE001
            return Outcome.failed(f"获取 VCPedia 年度模板失败：{exc}")
        if not template_text:
            return Outcome.failed(f"VCPedia 年度模板为空或缺失：{template_title}")
        titles = parse_song_titles_from_template(template_text)
        max_songs = int(self.option("max_songs", 12) or 12)
        discovered = 0
        skipped_existing = 0
        fetch_failed = 0
        written = 0
        failed_names: list[str] = []
        for title in titles:
            existing = self.db.query_one("SELECT id FROM knowledge_songs WHERE name=?", (title,))
            if existing is not None:
                skipped_existing += 1
                continue
            if discovered >= max_songs:
                break
            discovered += 1
            try:
                page = await self._fetch_wikitext(title)
            except Exception as exc:  # noqa: BLE001
                log.info("VCPedia 抓取 %s 失败：%s", title, exc)
                page = None
            if not page:
                fetch_failed += 1
                failed_names.append(title)
                continue
            intro, lyrics = parse_song_page(page)
            if not intro and not lyrics:
                fetch_failed += 1
                failed_names.append(title)
                continue
            now = now_iso()
            song_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"song:vcpedia:{title}"))
            content = f"《{title}》\n简介：{intro or '暂无简介'}\n歌词：\n{lyrics or '暂无歌词'}"
            try:
                memory_id, _ = await self.memory.write_item(
                    kind="song",
                    source_key=f"song:vcpedia:{title}",
                    content=content[:10000],
                    title=title,
                    speaker="vcpedia",
                    occurred_at=now,
                    meta={"song_id": song_id, "source": "vcpedia"},
                )
                with self.db.transaction():
                    self.db.insert(
                        "knowledge_songs",
                        {
                            "id": song_id,
                            "name": title,
                            "safe_name": re.sub(r"[^\w\u4e00-\u9fff]+", "_", title).strip("_")[:80] or song_id[:8],
                            "introduction": intro[:2000],
                            "lyrics": lyrics,
                            "occurred_at": now,
                            "created_at": now,
                            "updated_at": now,
                            "memory_id": memory_id,
                        },
                    )
                written += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("歌曲知识写入失败 %s：%s", title, exc)
                fetch_failed += 1
                failed_names.append(title)
        detail = {
            "year": year,
            "total_titles": len(titles),
            "discovered": discovered,
            "written": written,
            "skipped_existing": skipped_existing,
            "fetch_failed": fetch_failed,
            "failed_names": failed_names[:10],
        }
        if discovered == 0:
            return Outcome.skipped("没有发现新的歌曲条目", **detail)
        return Outcome.completed(f"发现 {discovered} 首新歌，写入知识库 {written} 首", **detail)


# ============================================================================
# 自动学歌（可选 worker）与 QQ 凭据刷新
# ============================================================================


@dataclass
class WorkerResult:
    exit_code: int
    stdout: str
    stderr: str


async def _default_runner(args: list[str], cwd: Path, env: dict[str, str], timeout: float) -> WorkerResult:
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return WorkerResult(exit_code=-9, stdout="", stderr="TIMEOUT")
    return WorkerResult(process.returncode or 0, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace"))


class AutoSongLearnerTask(_TaskBase):
    key = "auto_song_learner"
    title = "自动学歌"

    def __init__(
        self,
        config: Config,
        db: Database,
        events: EventStore,
        memory: MemoryService,
        moments: MomentsService,
        llm: Any,
        prompts: PromptLibrary,
        singing_dir: Path,
        default_credential_file: Path,
        *,
        runner: Callable[[list[str], Path, dict[str, str], float], Awaitable[WorkerResult]] | None = None,
    ) -> None:
        super().__init__(config)
        self.db = db
        self.events = events
        self.memory = memory
        self.moments = moments
        self.llm = llm
        self.prompts = prompts
        self.singing_dir = Path(singing_dir)
        self.default_credential_file = Path(default_credential_file)
        self.runner = runner or _default_runner

    def _metadata_path(self) -> Path:
        return self.singing_dir / "metadata.json"

    def _load_metadata(self) -> dict[str, Any]:
        path = self._metadata_path()
        if not path.is_file():
            return {"wished_songs": {}, "recently_learned": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {"wished_songs": {}, "recently_learned": []}
            data.setdefault("wished_songs", {})
            data.setdefault("recently_learned", [])
            return data
        except (OSError, ValueError):
            return {"wished_songs": {}, "recently_learned": []}

    def _save_metadata(self, data: dict[str, Any]) -> None:
        path = self._metadata_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".metadata-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _credential_file(self) -> Path:
        value = str(self.option("credential_file", "") or "").strip()
        return Path(value) if value else self.default_credential_file

    def _resource_dir(self) -> Path:
        value = str(self.option("resource_dir", "") or "").strip()
        return Path(value) if value else Path("")

    def _song_learner_dir(self) -> Path:
        value = str(self.option("song_learner_dir", "") or "").strip()
        return Path(value) if value else Path("")

    def _check_environment(self) -> str | None:
        resource_dir = self._resource_dir()
        if not str(self.option("resource_dir", "") or "").strip() or not resource_dir.is_dir():
            return "未配置学歌资源目录（world.tasks.auto_song_learner.resource_dir）"
        required = (
            "msst/configs/model_bs_roformer_ep_317_sdr_12.9755.yaml",
            "msst/pretrain/model_bs_roformer_ep_317_sdr_12.9755.ckpt",
            "msst/configs/model_mel_band_roformer_denoise.yaml",
            "msst/pretrain/dereverb_mel_band_roformer_anvuew_sdr_19.1729.ckpt",
        )
        missing = [rel for rel in required if not (resource_dir / rel).is_file()]
        if missing:
            return "学歌组件缺少模型资源：" + "、".join(missing)
        learner_dir = self._song_learner_dir()
        if not str(self.option("song_learner_dir", "") or "").strip() or not (learner_dir / "run_song_workflow.py").is_file():
            return "未配置学歌组件目录（需包含上游 run_song_workflow.py）"
        if not self._credential_file().is_file():
            return f"缺少 QQ 音乐凭据文件：{self._credential_file()}"
        try:
            import importlib.util

            if importlib.util.find_spec("qqmusic_api") is None:
                return "未安装可选组件 qqmusic-api-python"
        except Exception:  # noqa: BLE001
            return "未安装可选组件 qqmusic-api-python"
        if not self.llm.is_configured("assist", require_key=False):
            return "未配置辅助模型，无法进行歌曲分段"
        return None

    async def _segment(self, directory: Path, name: str) -> None:
        clear = directory / f"{name}.clear.lrc"
        if not clear.is_file():
            raise RuntimeError(f"缺少 {clear.name}，无法进行 LLM 分段")
        raw = clear.read_text(encoding="utf-8", errors="replace")
        lyrics = "\n".join(re.sub(r"^\[[^\]]*\]", "", line).strip() for line in raw.splitlines() if line.strip())
        lyrics = re.sub(r"^\[[^\]]*\]", "", lyrics).strip()
        prompt = self.prompts.render("song_segmentation_prompt", lyrics=lyrics)
        answer = await self.llm.chat(
            [{"role": "user", "content": prompt}], provider="assist", temperature=0.2, max_tokens=4096
        )
        if not answer.strip():
            raise RuntimeError("分段模型返回空文本")
        (directory / f"{name}.llm.lrc").write_text(answer.strip(), encoding="utf-8")
        status_path = directory / "workflow_status.json"
        try:
            status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
        except ValueError:
            status = {}
        if isinstance(status, dict):
            status["generate_llm_lrc"] = True
            status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")

    def _parse_marker(self, text: str, prefix: str) -> str | None:
        for line in (text or "").splitlines():
            stripped = line.strip()
            if stripped.startswith(prefix):
                return stripped[len(prefix):].strip()
        return None

    async def _learn_one(self, entry_key: str, entry: dict[str, Any], metadata: dict[str, Any], day: str) -> tuple[str, str]:
        safe_name = str(entry.get("safe_name") or entry_key).strip()
        if not safe_name or any(token in safe_name for token in ("..", "/", "\\")):
            return "failed", "歌曲名非法"
        learner_dir = self._song_learner_dir()
        resource_dir = self._resource_dir()
        songs_dir = self.singing_dir / "songs"
        songs_dir.mkdir(parents=True, exist_ok=True)
        work_dir = self.singing_dir / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        timeout = float(self.option("timeout_seconds", 1200) or 1200)
        env = {k: v for k, v in os.environ.items() if "KEY" not in k.upper() and "TOKEN" not in k.upper() and "SECRET" not in k.upper()}
        env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
        base_args = [
            sys.executable,
            str(learner_dir / "run_song_workflow.py"),
            safe_name,
            "--defer_segmentation",
            "--output_dir",
            str(songs_dir),
            "--resource_root",
            str(resource_dir),
            "--credential_file",
            str(self._credential_file()),
            "--no_auto_login",
            "--singer_name",
            self.prompts.character_name,
        ]
        result = await self.runner(base_args, work_dir, env, timeout)
        output = result.stdout or ""
        if result.exit_code != 0:
            error_line = self._parse_marker(result.stderr or output, "[SONGLEARNER_ERROR]") or (result.stderr or output)[-300:]
            return "failed", error_line or f"worker 退出码 {result.exit_code}"
        segment_name = self._parse_marker(output, "[SEGMENT]")
        if segment_name:
            actual = segment_name
            directory = (songs_dir / actual).resolve()
            if directory.parent != songs_dir.resolve() or not directory.is_dir():
                return "failed", "worker 返回了非法的歌曲目录"
            try:
                await self._segment(directory, actual)
            except Exception as exc:  # noqa: BLE001
                return "failed", f"LLM 分段失败：{exc}"
            args2 = list(base_args)
            args2[2] = actual
            result = await self.runner(args2, work_dir, env, timeout)
            output = result.stdout or ""
            if result.exit_code != 0:
                error_line = self._parse_marker(result.stderr or output, "[SONGLEARNER_ERROR]") or (result.stderr or output)[-300:]
                return "failed", error_line or f"worker 退出码 {result.exit_code}"
        learned = self._parse_marker(output, "[RESULT]")
        if learned and ":" in learned:
            learned = learned.split(":", 1)[1].strip()
        learned_name = learned or safe_name
        directory = songs_dir / learned_name
        audio = next((p for p in (directory / f"{learned_name}.cleaned.mp3", directory / f"{learned_name}.mp3") if p.is_file()), None)
        if audio is None or not (directory / f"{learned_name}.json").is_file():
            return "failed", "worker 未产出完整曲目文件（缺少音频或曲目 JSON）"
        return "learned", learned_name

    async def _announce_learned(self, learned_name: str, day: str) -> dict[str, Any]:
        detail: dict[str, Any] = {}
        try:
            self.events.add_event(
                title=f"{self.prompts.character_name}学会了新歌",
                description=f"学会了《{learned_name}》",
                event_type="new_song",
                start_datetime=local_now(self.tz_name),
                source="world_song_learner",
                tz_name=self.tz_name,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("学会新歌事件写入失败：%s", exc)
        try:
            fact_id, _ = await self.memory.write_item(
                kind="accepted_fact",
                source_key=f"accepted_fact:song_learned:{learned_name}:{day}",
                content=f"洛天依学会了新歌《{learned_name}》，可以在聊天里唱给大家听了。",
                speaker="system",
                title="学会新歌",
                occurred_at=now_iso(),
                meta={"song_id": learned_name, "source": "song_learned"},
            )
            detail["memory_item_id"] = fact_id
        except Exception as exc:  # noqa: BLE001
            log.warning("学会新歌记忆写入失败：%s", exc)
        try:
            if self.llm.is_configured("assist", require_key=False):
                prompt = self.prompts.render(
                    "dynamic_post_prompt",
                    character_name=self.prompts.character_name,
                    character_persona=self.prompts.character_persona,
                    speaking_style=self.prompts.speaking_style,
                    instruction=f"分享自己学会了新歌《{learned_name}》这件事。",
                    structured_context=f"新学会的歌曲：《{learned_name}》。",
                    dynamic_type="song_learned",
                )
                content = (await self.llm.chat([{"role": "user", "content": prompt}], provider="assist", temperature=0.8, max_tokens=400)).strip()
            else:
                content = f"今天学会了《{learned_name}》呢～好想唱给大家听呀！"
            if content:
                post, created = await self.moments.publish_agent_post(
                    content=content, source_type="song_learned", source_id=learned_name, visibility="public", allow_comment=True
                )
                if created:
                    await self.moments.index_post_memory(post["id"])
                detail["dynamic_id"] = post["id"]
        except Exception as exc:  # noqa: BLE001
            detail["dynamic_error"] = str(exc)[:200]
        return detail

    async def run(self) -> Outcome:
        metadata = self._load_metadata()
        wished: dict[str, Any] = metadata.get("wished_songs") or {}
        max_attempts = int(self.option("max_attempts", 3) or 3)
        pending = [
            (key, entry)
            for key, entry in wished.items()
            if isinstance(entry, dict) and entry.get("status") in ("pending", "awaiting_audio") and int(entry.get("attempt_count") or 0) < max_attempts
        ]
        if not pending:
            return Outcome.skipped("没有待学习的歌曲愿望", pending=0)
        problem = self._check_environment()
        if problem:
            return Outcome.failed(problem, pending=len(pending), dependency_unavailable=True)
        day = local_now(self.tz_name).date().isoformat()
        learned_names: list[str] = []
        failed_names: list[str] = []
        announced: list[dict[str, Any]] = []
        for key, entry in pending[:3]:
            status, info = await self._learn_one(key, entry, metadata, day)
            if status == "learned":
                entry["status"] = "learned"
                entry.pop("failure_reason", None)
                entry["last_attempt"] = day
                entries = metadata.setdefault("recently_learned", [])
                if isinstance(entries, list) and info not in entries:
                    entries.append(info)
                    del entries[:-20]
                learned_names.append(info)
                announced.append({"name": info, **await self._announce_learned(info, day)})
            else:
                entry["attempt_count"] = int(entry.get("attempt_count") or 0) + 1
                entry["last_attempt"] = day
                entry["failure_reason"] = info[:300]
                entry["status"] = "abandoned" if entry["attempt_count"] >= max_attempts else "awaiting_audio"
                failed_names.append(f"{key}: {info}")
            wished[key] = entry
        metadata["wished_songs"] = wished
        self._save_metadata(metadata)
        detail = {"learned": learned_names, "failed": failed_names, "announced": announced}
        if failed_names and not learned_names:
            return Outcome.failed("学歌失败：" + failed_names[0], **detail)
        if failed_names:
            return Outcome.failed(f"学会 {len(learned_names)} 首，{len(failed_names)} 首失败", **detail)
        return Outcome.completed(f"学会了新歌：{'、'.join(learned_names)}", **detail)


class QQMusicCredentialRefreshTask(_TaskBase):
    key = "qq_music_credential_refresh"
    title = "QQ 音乐凭据刷新"

    def __init__(self, config: Config, default_credential_file: Path) -> None:
        super().__init__(config)
        self.default_credential_file = Path(default_credential_file)

    def _credential_file(self) -> Path:
        value = str(self.option("credential_file", "") or "").strip()
        return Path(value) if value else self.default_credential_file

    async def run(self) -> Outcome:
        path = self._credential_file()
        if not path.is_file():
            return Outcome.skipped("尚未配置 QQ 音乐凭据，跳过刷新", configured=False)
        try:
            import importlib.util

            has_sdk = importlib.util.find_spec("qqmusic_api") is not None
        except Exception:  # noqa: BLE001
            has_sdk = False
        if not has_sdk:
            return Outcome.failed("未安装可选组件 qqmusic-api-python，无法刷新 QQ 音乐凭据", dependency_unavailable=True)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return Outcome.failed(f"读取 QQ 音乐凭据失败：{exc}")
        refresh_before = int(self.option("refresh_before_seconds", 86400) or 86400)
        created = data.get("musickey_create_time")
        expires_in = data.get("key_expires_in")
        try:
            remaining = float(created) + float(expires_in) - time.time()
        except (TypeError, ValueError):
            remaining = -1
        if remaining > refresh_before:
            return Outcome.completed("QQ 音乐凭据仍然有效，无需刷新", refreshed=False, remaining_seconds=int(remaining))
        try:
            from qqmusic_api import login as qq_login  # type: ignore

            credential_cls = None
            for module_name in ("qqmusic_api",):
                try:
                    module = __import__(module_name)
                    credential_cls = getattr(module, "Credential", None)
                except Exception:  # noqa: BLE001
                    credential_cls = None
            credential = credential_cls.model_validate(data) if credential_cls is not None else data
            refreshed = await qq_login.refresh_credential(credential)
            if hasattr(refreshed, "model_dump"):
                payload = refreshed.model_dump()
            elif isinstance(refreshed, dict):
                payload = refreshed
            else:
                payload = {**data, **{k: getattr(refreshed, k) for k in dir(refreshed) if not k.startswith("_") and isinstance(getattr(refreshed, k, None), (str, int, float, type(None)))}}
            merged = {**data, **payload}
            fd, tmp = tempfile.mkstemp(prefix=".qqcred-", suffix=".tmp", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(merged, handle, ensure_ascii=False, indent=2)
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            return Outcome.completed("QQ 音乐凭据已刷新", refreshed=True)
        except Exception as exc:  # noqa: BLE001
            return Outcome.failed(f"QQ 音乐凭据刷新失败：{type(exc).__name__}: {exc}；请在设置中重新扫码登录")
