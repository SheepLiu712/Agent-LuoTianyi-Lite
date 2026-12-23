package com.agentluo.probe

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.os.Build
import android.os.SystemClock
import android.util.Log
import java.nio.ByteBuffer
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.math.sqrt

// 每个播放编号独占一条有界队列。空包是输入结束标记，队列暂空只表示等待。
internal class PlaybackRequest(val id: String, val kind: String, val path: String, val volume: Double) {
    private val chunks = ArrayBlockingQueue<ByteArray>(10)
    @Volatile var stopped = false
        private set
    private var ended = false

    fun accepts(next: String): Boolean =
        stopped || kind == "touch" || (kind == "replay" && next != "touch") ||
            (next != "replay" && next != "touch")

    fun cancel() {
        stopped = true
        chunks.clear() // 唤醒等待空间的写入者
        chunks.offer(ByteArray(0))
    }

    @Synchronized fun offer(bytes: ByteArray): Boolean {
        if (path.isNotEmpty() || ended || stopped) return false
        var offset = 0
        do {
            val end = minOf(offset + 4800, bytes.size) // 至多 100 毫秒一块
            val part = bytes.copyOfRange(offset, end)
            while (!stopped && !chunks.offer(part, 20, TimeUnit.MILLISECONDS)) continue
            if (stopped) return false
            offset = end
        } while (offset < bytes.size)
        ended = bytes.isEmpty()
        return true
    }

    fun next(): ByteArray? = chunks.poll(20, TimeUnit.MILLISECONDS)
}

/** 单输出设备。新任务在上一任务释放设备后启动，完成回执只由工作线程发送。 */
class Playback(
    context: Context,
    private val signal: (id: String, event: String, positionMs: Long, level: Double) -> Unit
) {
    private val manager = requireNotNull(context.getSystemService(AudioManager::class.java))
    private val attributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
    private val worker = Executors.newSingleThreadExecutor { Thread(it, "LitePlayback") }
    @Volatile private var current: PlaybackRequest? = null

    fun start(id: String, kind: String, path: String, volume: Double): Boolean {
        require(id.isNotEmpty() && volume.isFinite())
        synchronized(this) {
            check(!worker.isShutdown)
            val old = current
            if (old?.id == id) return !old.stopped
            if (old == null || old.accepts(kind)) {
                old?.cancel()
                val next = PlaybackRequest(id, kind, path, volume.coerceIn(0.0, 1.0))
                current = next
                worker.execute { play(next) }
                return true
            }
        }
        signal(id, "stopped", 0, 0.0)
        return false
    }

    fun write(id: String, data: ByteArray): Boolean =
        current?.takeIf { it.id == id }?.offer(data) ?: false

    @Synchronized fun stop(id: String) {
        current?.takeIf { id.isEmpty() || it.id == id }?.cancel()
    }

    @Synchronized fun close() {
        stop("")
        worker.shutdown()
    }

    private fun play(item: PlaybackRequest) {
        var result = "completed"
        val output = TrackOutput(item, attributes, signal)
        try {
            if (!item.stopped) withFocus(item) {
                try {
                    if (item.path.isEmpty()) output.stream() else output.file()
                    output.drain()
                } finally {
                    output.release()
                }
            }
        } catch (e: Exception) {
            if (!item.stopped) Log.e("LitePlayback", "音频播放失败 ${e.javaClass.simpleName}")
            result = "failed"
        } finally {
            synchronized(this) {
                if (item.stopped) result = "stopped"
                if (current === item) current = null
                item.cancel()
            }
            signal(item.id, result, output.positionMs, 0.0)
        }
    }

    @Suppress("DEPRECATION")
    private fun withFocus(item: PlaybackRequest, body: () -> Unit) {
        val listener = AudioManager.OnAudioFocusChangeListener { change ->
            if (change < 0) item.cancel()
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                .setAudioAttributes(attributes).setWillPauseWhenDucked(true)
                .setOnAudioFocusChangeListener(listener).build()
            check(manager.requestAudioFocus(focus) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED)
            try { body() } finally { manager.abandonAudioFocusRequest(focus) }
        } else {
            check(manager.requestAudioFocus(listener, AudioManager.STREAM_MUSIC,
                AudioManager.AUDIOFOCUS_GAIN_TRANSIENT) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED)
            try { body() } finally { manager.abandonAudioFocus(listener) }
        }
    }
}

private class TrackOutput(
    private val item: PlaybackRequest,
    private val attributes: AudioAttributes,
    private val signal: (String, String, Long, Double) -> Unit
) {
    private var track: AudioTrack? = null
    private var sampleRate = 0
    private var frameBytes = 0
    private var submitted = 0L
    private var lastReport = -1L
    private val levels = ArrayDeque<Pair<Long, Double>>()
    var positionMs = 0L
        private set

    private fun configure(rate: Int, channels: Int) {
        check(rate > 0 && channels in 1..2)
        if (track != null) {
            check(rate == sampleRate && channels * 2 == frameBytes)
            return
        }
        sampleRate = rate
        frameBytes = channels * 2
        val mask = if (channels == 1) AudioFormat.CHANNEL_OUT_MONO else AudioFormat.CHANNEL_OUT_STEREO
        val minimum = AudioTrack.getMinBufferSize(rate, mask, AudioFormat.ENCODING_PCM_16BIT)
        check(minimum > 0)
        val device = AudioTrack.Builder().setAudioAttributes(attributes)
            .setAudioFormat(AudioFormat.Builder().setSampleRate(rate).setChannelMask(mask)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
            .setBufferSizeInBytes(maxOf(minimum, (rate / 10) * frameBytes))
            .setTransferMode(AudioTrack.MODE_STREAM).build()
        track = device
        check(device.state == AudioTrack.STATE_INITIALIZED)
        check(device.setVolume(item.volume.toFloat()) == AudioTrack.SUCCESS)
        if (Build.VERSION.SDK_INT >= 31) device.setStartThresholdInFrames(minOf(rate / 25, device.bufferSizeInFrames))
        device.play()
    }

    private fun progress(): Long {
        val head = minOf(requireNotNull(track).playbackHeadPosition.toLong() and 0xffffffffL, submitted)
        if (item.stopped || head == 0L) return head
        positionMs = head * 1000 / sampleRate
        while (levels.isNotEmpty() && levels.first().first <= head) levels.removeFirst()
        if (lastReport < 0 || positionMs - lastReport >= 40 || (head == submitted && lastReport != positionMs)) {
            val event = if (lastReport < 0) "started" else "progress"
            lastReport = positionMs
            signal(item.id, event, positionMs, levels.firstOrNull()?.second ?: 0.0)
        }
        return head
    }

    // 限制单次写入长度；设备背压只阻塞工作线程，不阻塞切后台或停止命令。
    private fun pcm(bytes: ByteArray, size: Int = bytes.size, padding: Boolean = false) {
        check(size % frameBytes == 0)
        val device = requireNotNull(track)
        var offset = 0
        var deadline = SystemClock.elapsedRealtime() + 5000
        while (offset < size && !item.stopped) {
            val length = minOf(size - offset, (sampleRate / 40) * frameBytes)
            val written = device.write(bytes, offset, length, AudioTrack.WRITE_NON_BLOCKING)
            check(written >= 0 && written % frameBytes == 0)
            if (written == 0) {
                check(SystemClock.elapsedRealtime() < deadline)
                Thread.sleep(5)
            } else {
                if (!padding) {
                    submitted += written / frameBytes
                    var power = 0.0
                    for (index in offset until offset + written step 2) {
                        val sample = (bytes[index + 1].toInt() shl 8) or (bytes[index].toInt() and 255)
                        power += sample.toDouble() * sample
                    }
                    levels.addLast(submitted to (sqrt(power * 2 / written) / 6000).coerceAtMost(1.0))
                }
                offset += written
                deadline = SystemClock.elapsedRealtime() + 5000
            }
            val head = progress()
            if (padding && head == submitted) return
        }
    }

    fun stream() {
        configure(24000, 1)
        var tail = ByteArray(0)
        while (!item.stopped) {
            val chunk = item.next()
            if (chunk == null) {
                progress()
                continue
            }
            if (chunk.isEmpty()) {
                check(tail.isEmpty())
                return
            }
            val data = if (tail.isEmpty()) chunk else tail + chunk
            val count = data.size - data.size % frameBytes
            pcm(data, count)
            tail = data.copyOfRange(count, data.size)
        }
    }

    fun drain() {
        if (item.stopped) return
        check(submitted > 0)
        val device = requireNotNull(track)
        // 短尾段可能达不到 Android 的重新起播阈值。静音填充不计入正式播放头。
        if (progress() < submitted) pcm(ByteArray(device.bufferSizeInFrames * frameBytes), padding = true)
        val end = SystemClock.elapsedRealtime() + 5000
        while (!item.stopped && progress() < submitted) {
            check(SystemClock.elapsedRealtime() < end)
            Thread.sleep(5)
        }
    }

    fun release() {
        val device = track ?: return
        try {
            device.pause()
            device.flush()
        } finally {
            device.release()
        }
    }

    // 使用系统提取器读取本机录音。随包 WAV 已经是 PCM，压缩录音才走 MediaCodec。
    fun file() {
        val source = MediaExtractor()
        try {
            source.setDataSource(item.path)
            val index = (0 until source.trackCount).first {
                source.getTrackFormat(it).getString(MediaFormat.KEY_MIME)?.startsWith("audio/") == true
            }
            source.selectTrack(index)
            val format = source.getTrackFormat(index)
            val mime = requireNotNull(format.getString(MediaFormat.KEY_MIME))
            if (mime == MediaFormat.MIMETYPE_AUDIO_RAW) {
                configureFormat(format)
                val capacity = if (format.containsKey(MediaFormat.KEY_MAX_INPUT_SIZE))
                    format.getInteger(MediaFormat.KEY_MAX_INPUT_SIZE).coerceIn(65536, 1048576) else 65536
                val buffer = ByteBuffer.allocate(capacity)
                while (!item.stopped) {
                    buffer.clear()
                    val length = source.readSampleData(buffer, 0)
                    if (length < 0) break
                    pcm(buffer.array(), length)
                    if (!source.advance()) break
                }
            } else {
                decode(source, format, mime)
            }
        } finally {
            source.release()
        }
    }

    private fun configureFormat(format: MediaFormat) {
        if (format.containsKey(MediaFormat.KEY_PCM_ENCODING)) {
            check(format.getInteger(MediaFormat.KEY_PCM_ENCODING) == AudioFormat.ENCODING_PCM_16BIT)
        }
        configure(format.getInteger(MediaFormat.KEY_SAMPLE_RATE), format.getInteger(MediaFormat.KEY_CHANNEL_COUNT))
    }

    private fun decode(source: MediaExtractor, format: MediaFormat, mime: String) {
        val decoder = MediaCodec.createDecoderByType(mime)
        try {
            decoder.configure(format, null, null, 0)
            decoder.start()
            var ended = false
            val info = MediaCodec.BufferInfo()
            var lastFrame = SystemClock.elapsedRealtime()
            while (!item.stopped) {
                check(SystemClock.elapsedRealtime() - lastFrame < 10000) { "解码器没有输出" }
                val input = if (ended) -1 else decoder.dequeueInputBuffer(5000)
                if (input >= 0) {
                    val length = source.readSampleData(requireNotNull(decoder.getInputBuffer(input)), 0)
                    if (length < 0) {
                        decoder.queueInputBuffer(input, 0, 0, 0L, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                        ended = true
                    } else {
                        decoder.queueInputBuffer(input, 0, length, source.sampleTime, 0)
                        source.advance()
                    }
                }
                val output = decoder.dequeueOutputBuffer(info, 5000)
                if (output == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) configureFormat(decoder.outputFormat)
                if (output >= 0) {
                    try {
                        if (info.size > 0) {
                            val buffer = requireNotNull(decoder.getOutputBuffer(output))
                            val bytes = ByteArray(info.size)
                            buffer.get(bytes)
                            pcm(bytes)
                            lastFrame = SystemClock.elapsedRealtime()
                        }
                    } finally {
                        decoder.releaseOutputBuffer(output, false)
                    }
                    if ((info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) break
                }
            }
        } finally {
            decoder.release()
        }
    }
}
