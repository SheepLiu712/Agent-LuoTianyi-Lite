from __future__ import annotations

import io
import logging
import threading
import time
import wave
from collections import deque
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

log = logging.getLogger(__name__)


class AudioPlayer(QObject):
    """基于 QMediaPlayer 的本地音频播放：TTS、试听与演唱片段切片。"""

    started = Signal(str)  # kind: message | preview | sing
    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._player = QMediaPlayer(self)
        self._output = QAudioOutput(self)
        self._player.setAudioOutput(self._output)
        self._end_ms: int | None = None
        self._kind = "message"
        self._volume = 1.0
        self._player.positionChanged.connect(self._on_position)
        self._player.errorOccurred.connect(self._on_error)
        self._player.playbackStateChanged.connect(self._on_state)
        self._guard = QTimer(self)
        self._guard.setInterval(120)
        self._guard.timeout.connect(self._check_end)

    def set_volume(self, value: float) -> None:
        self._volume = max(0.0, min(1.0, float(value)))
        self._output.setVolume(self._volume)

    def set_speed(self, value: float) -> None:
        self._player.setPlaybackRate(max(0.5, min(2.0, float(value))))

    def play_file(self, path: str | Path, *, kind: str = "message", start_ms: int = 0, end_ms: int | None = None) -> bool:
        target = Path(path)
        if not target.is_file():
            self.failed.emit(f"音频文件不存在：{target.name}")
            return False
        self._kind = kind
        self._end_ms = end_ms
        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(str(target.resolve())))
        if start_ms > 0 and end_ms is not None:
            # 等媒体加载后定位
            def _seek_play(media_status: int = 0) -> None:
                try:
                    self._player.mediaStatusChanged.disconnect(_seek_play)
                except Exception:  # noqa: BLE001
                    pass
                self._player.setPosition(int(start_ms))
                self._player.play()

            self._player.mediaStatusChanged.connect(_seek_play)
            QTimer.singleShot(1500, _seek_play)
        else:
            self._player.play()
        self._guard.start()
        return True

    def stop(self) -> None:
        self._guard.stop()
        self._end_ms = None
        if self._player.playbackState() != QMediaPlayer.PlaybackState.StoppedState:
            self._player.stop()

    def _check_end(self) -> None:
        if self._end_ms is not None and self._player.position() >= self._end_ms:
            self.stop()
            self.finished.emit(self._kind)

    def _on_position(self, position: int) -> None:
        if self._end_ms is not None and position >= self._end_ms:
            self.stop()
            self.finished.emit(self._kind)

    def _on_state(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.started.emit(self._kind)
        elif state == QMediaPlayer.PlaybackState.StoppedState:
            self._guard.stop()
            self.finished.emit(self._kind)

    def _on_error(self, error: QMediaPlayer.Error, message: str = "") -> None:
        if error != QMediaPlayer.Error.NoError:
            self.failed.emit(message or "音频播放失败")


class RecorderError(RuntimeError):
    pass


class SoundDeviceRecorder:
    """语音消息录音（16kHz 单声道 PCM16 → WAV）。真实麦克风采集需在交互桌面验证。"""

    SAMPLE_RATE = 16000

    def __init__(self, max_seconds: float = 120.0) -> None:
        self.max_seconds = max_seconds
        self._stream: Any = None
        self._frames: list[bytes] = []
        self._lock = threading.Lock()
        self._started = 0.0

    def start(self) -> None:
        if self._stream is not None:
            raise RecorderError("已经在录音中")
        try:
            import sounddevice as sd

            self._frames = []
            self._started = time.time()

            def callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
                with self._lock:
                    self._frames.append(bytes(indata))

            self._stream = sd.InputStream(samplerate=self.SAMPLE_RATE, channels=1, dtype="int16", callback=callback, blocksize=1600)
            self._stream.start()
        except Exception as exc:  # noqa: BLE001
            self._stream = None
            raise RecorderError(f"无法打开麦克风：{exc}") from exc

    def stop(self) -> tuple[bytes, int]:
        stream, self._stream = self._stream, None
        if stream is None:
            raise RecorderError("当前没有在录音")
        try:
            stream.stop()
            stream.close()
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            frames, self._frames = self._frames, []
        pcm = b"".join(frames)
        duration_ms = int((time.time() - self._started) * 1000)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(self.SAMPLE_RATE)
            writer.writeframes(pcm)
        return buffer.getvalue(), duration_ms

    def cancel(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            self._frames = []

    def is_recording(self) -> bool:
        return self._stream is not None


class SoundDeviceCallAudio:
    """实时通话音频门面：sounddevice 采集 16k PCM16，播放 24k PCM16。真实全双工需交互桌面验收。"""

    def __init__(self) -> None:
        self._loop: Any = None
        self._call: Any = None
        self._capture: Any = None
        self._playback: Any = None
        self._queue: deque[bytes] = deque()
        self._lock = threading.Lock()
        self._play_buffer = bytearray()
        self.last_error: str = ""

    def attach(self, loop: Any, call: Any) -> None:
        self._loop = loop
        self._call = call

    async def start_capture(self) -> None:
        try:
            import sounddevice as sd

            loop, call = self._loop, self._call

            def callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
                if loop is None or call is None:
                    return
                chunk = bytes(indata)
                try:
                    import asyncio

                    asyncio.run_coroutine_threadsafe(call.push_audio(chunk), loop)
                except Exception:  # noqa: BLE001
                    pass

            self._capture = sd.InputStream(samplerate=16000, channels=1, dtype="int16", callback=callback, blocksize=640)
            self._capture.start()
            self._playback = sd.OutputStream(samplerate=24000, channels=1, dtype="int16", callback=self._output_callback, blocksize=960)
            self._playback.start()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"无法打开通话音频设备：{exc}"
            await self.stop_capture()
            raise RuntimeError(self.last_error) from exc

    def _output_callback(self, outdata, frames, time_info, status) -> None:  # noqa: ANN001
        needed = frames * 2  # int16 mono bytes
        with self._lock:
            while len(self._play_buffer) < needed and self._queue:
                self._play_buffer.extend(self._queue.popleft())
            chunk = bytes(self._play_buffer[:needed])
            del self._play_buffer[:needed]
        if not chunk:
            outdata.fill(0)
            return
        if len(chunk) < needed:
            chunk += b"\x00" * (needed - len(chunk))
        outdata[:] = memoryview(chunk).cast("h") if False else __import__("numpy").frombuffer(chunk, dtype="int16").reshape(-1, 1)

    async def play_pcm16(self, pcm: bytes, sample_rate: int) -> None:
        if not pcm:
            return
        with self._lock:
            self._queue.append(pcm)

    async def stop_playback(self) -> None:
        with self._lock:
            self._queue.clear()
            self._play_buffer.clear()

    async def stop_capture(self) -> None:
        for stream in (self._capture, self._playback):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass
        self._capture = None
        self._playback = None
        with self._lock:
            self._queue.clear()
            self._play_buffer.clear()

