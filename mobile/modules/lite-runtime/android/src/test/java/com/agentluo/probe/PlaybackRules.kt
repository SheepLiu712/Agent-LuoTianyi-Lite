package com.agentluo.probe

import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit

/** 可直接在 JVM 运行的优先级、队列背压和打断验收，不需要麦克风或音频设备。 */
fun main() {
    fun request(kind: String) = PlaybackRequest("play-$kind", kind, "", 1.0)
    for (kind in listOf("say", "sing")) {
        val formal = request(kind)
        check(!formal.accepts("replay"))
        check(!formal.accepts("touch"))
        check(request("replay").accepts(kind))
        check(request("touch").accepts(kind))
    }
    val replay = request("replay")
    check(replay.accepts("replay") && !replay.accepts("touch"))

    val stream = request("say")
    check(stream.next() == null) // 暂时没收到音频并不表示结束
    val input = ByteArray(9602) { it.toByte() }
    check(stream.offer(input))
    val received = requireNotNull(stream.next()) + requireNotNull(stream.next()) + requireNotNull(stream.next())
    check(received.contentEquals(input))
    check(stream.offer(ByteArray(0)))
    check(requireNotNull(stream.next()).isEmpty())
    check(!stream.offer(input))

    val interrupted = request("say")
    check(interrupted.offer(ByteArray(48000)))
    val writer = CompletableFuture.supplyAsync { interrupted.offer(input) }
    Thread.sleep(60)
    check(!writer.isDone)
    interrupted.cancel()
    check(!writer.get(1, TimeUnit.SECONDS))
    check(!interrupted.offer(input))
    check(interrupted.accepts("replay"))
    println("Playback rules OK")
}
