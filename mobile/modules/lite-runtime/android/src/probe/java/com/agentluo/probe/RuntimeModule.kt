package com.agentluo.probe

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.os.Build
import android.os.SystemClock
import android.system.Os
import android.system.OsConstants
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import java.util.concurrent.atomic.AtomicLong

internal object Interpreter {
    @Synchronized fun host(context: Context): com.chaquo.python.PyObject {
        if (!Python.isStarted()) Python.start(AndroidPlatform(context.applicationContext))
        return Python.getInstance().getModule("lite_host")
    }
}

class RuntimeModule : Module() {
    private val generation = AtomicLong()
    @Volatile private var foreground = true

    private fun host() = Interpreter.host(requireNotNull(appContext.reactContext))

    override fun definition() = ModuleDefinition {
        Name("LiteRuntime")
        Events("onLevel", "onExpression")
        OnActivityEntersBackground {
            foreground = false
            generation.incrementAndGet()
        }
        OnActivityEntersForeground { foreground = true }
        OnDestroy { generation.incrementAndGet() }

        AsyncFunction("probe") {
            val start = SystemClock.elapsedRealtime()
            val cache = requireNotNull(appContext.reactContext).cacheDir.absolutePath
            val data = host().callAttr("run", cache).toString()
            val device = "${Build.SUPPORTED_ABIS.first()} · API ${Build.VERSION.SDK_INT} · ${Os.sysconf(OsConstants._SC_PAGESIZE) / 1024} KB"
            Log.i("LiteProbe", "runtime $device $data")
            mapOf("data" to data, "device" to device, "ms" to SystemClock.elapsedRealtime() - start)
        }
        AsyncFunction("network") {
            host().callAttr("check_network").toString().also { Log.i("LiteProbe", it) }
        }
        AsyncFunction("speak") {
            val id = generation.incrementAndGet()
            val player = SamplePlayer({ foreground && generation.get() == id }, { name ->
                sendEvent("onExpression", mapOf("name" to name))
            }) { amount ->
                sendEvent("onLevel", mapOf("value" to amount))
            }
            try {
                host().callAttr("speak", player)
                player.finish().also { Log.i("LiteProbe", it.toString()) }
            } finally {
                player.release()
            }
        }
    }
}

// 只测 Python 分块交付、原生队列和实际播放头，不代表正式语音调度。
class SamplePlayer(private val active: () -> Boolean, private val expressionSink: (String) -> Unit,
                   private val level: (Double) -> Unit) {
    private val track = AudioTrack.Builder()
        .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
        .setAudioFormat(AudioFormat.Builder().setSampleRate(24000)
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT).setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
        .setBufferSizeInBytes(maxOf(7200, AudioTrack.getMinBufferSize(24000,
            AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)))
        .setTransferMode(AudioTrack.MODE_STREAM).build()
    private var frames = 0
    private var headBeforeLast = 0
    private var chunks = 0

    fun expression(name: String) = expressionSink(name)

    fun write(bytes: ByteArray): Boolean {
        if (!active()) return false
        headBeforeLast = track.playbackHeadPosition
        if (chunks == 0) track.play()
        check(track.write(bytes, 0, bytes.size, AudioTrack.WRITE_BLOCKING) == bytes.size)
        frames += bytes.size / 2
        chunks++
        level((bytes.indices.step(2).maxOf { kotlin.math.abs(bytes[it + 1].toInt()) } / 48.0).coerceAtMost(1.0))
        return true
    }

    fun finish(): Map<String, Int> {
        val deadline = SystemClock.elapsedRealtime() + 2500
        while (active() && track.playbackHeadPosition < frames) {
            check(SystemClock.elapsedRealtime() < deadline) { "播放头超时" }
            Thread.sleep(10)
        }
        check(active()) { "已切至后台" }
        check(headBeforeLast > 0) { "未在末包前开始播放" }
        return mapOf("frames" to frames, "played" to track.playbackHeadPosition,
            "early" to headBeforeLast, "chunks" to chunks)
    }

    fun release() {
        track.pause()
        track.flush()
        track.release()
        level(0.0)
    }
}
