package com.agentluo.probe

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import expo.modules.kotlin.Promise
import java.io.File
import java.util.UUID
import java.util.concurrent.Executors

class Documents(private val context: Context) {
    private val root = File(context.cacheDir, "transfers").apply {
        mkdirs()
        listFiles()?.filter { it.isFile }?.forEach { it.delete() }
    }
    private val worker = Executors.newSingleThreadExecutor()
    private var pending: Promise? = null
    private var active = false
    private var waiting: (() -> Unit)? = null
    @Synchronized fun foreground(enabled: Boolean) {
        active = enabled
        if (active) {
            val deliver = waiting
            waiting = null
            deliver?.invoke()
        }
    }
    @Synchronized private fun deliver(action: () -> Unit) {
        if (active) action() else waiting = action
    }
    private var output: File? = null
    private var kind = ""
    private val code = 4821

    @Synchronized fun pick(activity: Activity, type: String, export: String, promise: Promise) {
        if (pending != null || waiting != null) return promise.reject("BUSY", "文件选择器已打开", null)
        val target = if (type == "backup") file(export) else null
        val intent = Intent(if (target == null) Intent.ACTION_OPEN_DOCUMENT else Intent.ACTION_CREATE_DOCUMENT)
        intent.addCategory(Intent.CATEGORY_OPENABLE)
        intent.type = when (type) {
            "image", "avatar" -> "image/*"
            "backup" -> "application/zip"
            "archive" -> "*/*"
            else -> error("未知选择操作")
        }
        if (target != null) intent.putExtra(Intent.EXTRA_TITLE, "Agentluo-Lite-" + System.currentTimeMillis() + ".zip")
        pending = promise
        output = target
        kind = type
        try { activity.startActivityForResult(intent, code) }
        catch (e: Exception) { pending = null; output = null; target?.delete(); promise.reject("PICK", "无法打开文件选择器", null) }
    }

    fun file(id: String): File {
        require(UUID.fromString(id).toString() == id)
        return File(root, id)
    }

    @Synchronized fun result(request: Int, status: Int, uri: Uri?) {
        if (request != code) return
        val callback = pending ?: return
        pending = null
        val target = output
        val image = kind == "image" || kind == "avatar"
        output = null
        if (status != Activity.RESULT_OK || uri == null) {
            target?.delete()
            callback.resolve(null)
            return
        }
        worker.execute {
            val resolver = context.contentResolver
            val temp = target ?: file(UUID.randomUUID().toString())
            try {
                require(uri.scheme == "content")
                if (target != null) {
                    resolver.openOutputStream(uri, "wt")!!.use { out ->
                        target.inputStream().use { it.copyTo(out) }
                    }
                    val digest = java.security.MessageDigest.getInstance("SHA-256")
                    fun hash(input: java.io.InputStream) = input.use {
                        val buf = ByteArray(65536)
                        while (true) {
                            val n = it.read(buf)
                            if (n < 0) break
                            digest.update(buf, 0, n)
                        }
                        digest.digest()
                    }
                    check(hash(target.inputStream()).contentEquals(hash(resolver.openInputStream(uri)!!)))
                    target.delete()
                    callback.resolve(true)
                } else {
                    resolver.openInputStream(uri)!!.use { input ->
                        temp.outputStream().use { out ->
                            val buffer = ByteArray(65536)
                            var total = 0L
                            while (true) {
                                val count = input.read(buffer)
                                if (count < 0) break
                                total += count
                                require(!image || total <= 32L * 1024 * 1024) { "图片过大" }
                                out.write(buffer, 0, count)
                            }
                        }
                    }
                    deliver { callback.resolve(temp.name) }
                }
            } catch (e: Exception) {
                temp.delete()
                callback.reject("DOCUMENT", "文件读写或校验失败，请检查文件、权限和可用空间", null)
            }
        }
    }
}
