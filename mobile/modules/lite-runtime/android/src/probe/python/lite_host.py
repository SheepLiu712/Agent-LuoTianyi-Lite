"""阶段 0 设备自检。只访问随包样本和应用临时目录。"""
import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import wave
from pathlib import Path
from zoneinfo import ZoneInfo

import samples

ASSETS = Path(samples.__file__).parent


def check(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def search(folder):
    import numpy as np

    # 以随包曲名字符频次构造确定性向量，另加干扰项，测本地扫描而非语义模型。
    songs = json.loads((ASSETS / "catalog.json").read_text("utf-8"))["songs"]
    dims = 1024
    rng = np.random.default_rng(21)
    query = np.zeros(dims, dtype=np.float32)
    for char in songs[0]["title"]:
        query[ord(char) % dims] += 1
    query /= np.linalg.norm(query)
    db = sqlite3.connect(folder / "vectors.db")
    try:
        db.execute("CREATE TABLE vectors (id INTEGER PRIMARY KEY, v BLOB)")
        results = []
        for start, end in [(0, 1000), (1000, 10000)]:
            for offset in range(start, end, 250):
                block = rng.standard_normal((250, dims), dtype=np.float32)
                block /= np.linalg.norm(block, axis=1, keepdims=True)
                if offset == 0:
                    block[17] = query
                db.executemany("INSERT INTO vectors VALUES(?,?)",
                               ((offset + i, v.tobytes()) for i, v in enumerate(block)))
            db.commit()
            then = time.perf_counter()
            rows = db.execute("SELECT id, v FROM vectors ORDER BY id")
            best = (-2, None)
            while part := rows.fetchmany(250):
                vectors = np.frombuffer(b"".join(r[1] for r in part), np.float32).reshape(-1, dims)
                scores = vectors @ query
                i = int(scores.argmax())
                if scores[i] > best[0]:
                    best = float(scores[i]), part[i][0]
            check(best[1] == 17 and best[0] > 0.999, "向量排名错误")
            results.append(round((time.perf_counter() - then) * 1000))
        return results
    finally:
        db.close()


def storage(folder):
    from PIL import Image, ImageOps
    from agentluo_lite.infrastructure.storage.chat_db import ChatDB
    from agentluo_lite.infrastructure.storage.memory_db import MemoryDB

    image = Image.new("RGB", (36, 24), "skyblue")
    exif = image.getexif()
    exif[274] = 6
    image.save(folder / "photo.jpg", exif=exif)
    with Image.open(folder / "photo.jpg") as photo:
        check(ImageOps.exif_transpose(photo).size == (24, 36), "照片方向异常")
    MemoryDB(folder / "memory.db").close()
    path = folder / "chat.db"
    db = ChatDB(path)
    try:
        db.add_message(id="probe", role="user", content="小笼包！")
    finally:
        db.close()
    with sqlite3.connect(path) as source, sqlite3.connect(folder / "snapshot.db") as target:
        source.backup(target)
        check(target.execute("SELECT content FROM messages").fetchone()[0] == "小笼包！", "快照异常")
    source.close()
    target.close()


async def probe(cache):
    from jinja2 import Template
    from agentluo_lite.runtime.core import Core
    from agentluo_lite.interaction.chat.timing import input_deadline

    check(Core and input_deadline(0, 1, None) == 11, "未能复用输入等待")
    check(Template("{{ name }}").render(name="天依") == "天依", "模板异常")
    ZoneInfo("Asia/Shanghai")
    with tempfile.TemporaryDirectory(dir=cache) as work:
        folder = Path(work)
        await asyncio.to_thread(storage, folder)
        times = await asyncio.to_thread(search, folder)
        return json.dumps(dict(python=sys.version.split()[0], sqlite=sqlite3.sqlite_version, ms=times))


def run(cache):
    return asyncio.run(probe(cache))


def speak(sink):
    import numpy as np
    from agentluo_lite.interaction.touch import TouchService

    item = TouchService(ASSETS).react("head")
    sink.expression(item["expression"])
    with wave.open(str(item["audio_path"]), "rb") as audio:
        check(audio.getparams()[:3] == (1, 2, 32000), "触摸录音格式不符")
        data = np.frombuffer(audio.readframes(audio.getnframes()), "<i2")
    pcm = np.interp(np.arange(0, data.size, 4 / 3), np.arange(data.size), data).astype("<i2")
    for start in range(0, len(pcm), 1200):
        if not sink.write(pcm[start:start + 1200].tobytes()):
            return
        time.sleep(0.035)


async def network():
    import httpx
    from websockets.asyncio.client import connect

    async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
        response = await client.head("https://pypi.org/")
        response.raise_for_status()
    async with connect("wss://echo.websocket.org/", proxy=None, open_timeout=8, close_timeout=2) as ws:
        for n in range(3):
            value = f"lite-probe-{n}"
            await ws.send(value)
            async with asyncio.timeout(6):
                while await ws.recv() != value:
                    pass
            await asyncio.sleep(0.5)
    return "HTTPS · WSS × 3"


def check_network():
    return asyncio.run(network())
