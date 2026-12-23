package com.agentluo.probe

import android.content.Context
import android.os.PowerManager
import android.app.KeyguardManager
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyStore
import java.util.concurrent.atomic.AtomicLong
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

// 由进程持有，不保留 Activity，也不向 JS 暴露解密接口。
class Device(private val context: Context) {
    private val player = Playback(context, Engine::signal)
    @Synchronized fun play(id: String, kind: String, path: String, volume: Double): Boolean {
        if (generation() < 0) return false
        return player.start(id, kind, path, volume)
    }
    fun write(id: String, bytes: ByteArray) = player.write(id, bytes)
    fun stop(id: String) = player.stop(id)
    val documents = Documents(context)
    fun filePath(token: String) = documents.file(token).absolutePath
    fun imageUri(path: String): String {
        val file = java.io.File(path).canonicalFile
        require(file.path.startsWith(java.io.File(context.filesDir, "data/profiles").canonicalPath + "/"))
        return androidx.core.content.FileProvider.getUriForFile(context, context.packageName + ".lite.media", file).toString()
    }
    private val prefs = context.getSharedPreferences("display", Context.MODE_PRIVATE)
    fun theme() = prefs.getBoolean("dark", false)
    fun setTheme(dark: Boolean) { prefs.edit().putBoolean("dark", dark).apply() }
    private val power = context.getSystemService(PowerManager::class.java)
    private val lock = context.getSystemService(KeyguardManager::class.java)
    private val epoch = AtomicLong(0)
    @Volatile private var active = false
    @Volatile var events: ((String) -> Unit)? = null
    @Synchronized fun foreground(enabled: Boolean) {
        if (enabled != active) {
            active = false
            epoch.incrementAndGet()
            active = enabled
            if (!active) player.stop("")
            documents.foreground(enabled)
        }
    }
    fun generation(): Long {
        val token = epoch.get()
        return if (active && power.isInteractive && !lock.isDeviceLocked && epoch.get() == token) token else -1
    }
    fun unregister(receiver: android.content.BroadcastReceiver) = context.unregisterReceiver(receiver)
    fun publish(json: String) { events?.invoke(json) }

    private val key by lazy {
        val alias = "lite-model-v1"
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        store.getKey(alias, null) as SecretKey? ?: KeyGenerator.getInstance("AES", "AndroidKeyStore").run {
            init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
            generateKey()
        }
    }
    fun encrypt(binding: String, raw: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key)
        cipher.updateAAD(binding.toByteArray())
        return cipher.iv + cipher.doFinal(raw)
    }
    fun decrypt(binding: String, blob: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, blob, 0, 12))
        cipher.updateAAD(binding.toByteArray())
        return cipher.doFinal(blob, 12, blob.size - 12)
    }
}
