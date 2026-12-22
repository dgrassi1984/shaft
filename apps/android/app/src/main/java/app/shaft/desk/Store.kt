package app.shaft.desk

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** The pairing (base URL, device, secret) and the desk's own settings. The bearer is sealed with a Keystore key. */
data class Pairing(val baseUrl: String, val device: String, val secret: String, val name: String) {
    val bearer get() = "Bearer $device.$secret"
}

class Store(context: Context) {
    private val prefs = context.getSharedPreferences("desk", Context.MODE_PRIVATE)

    var pairing: Pairing?
        get() {
            val base = prefs.getString("base", null) ?: return null
            val device = prefs.getString("device", null) ?: return null
            val sealed = prefs.getString("secret", null) ?: return null
            val secret = try { open(sealed) } catch (_: Exception) { return null }
            return Pairing(base, device, secret, prefs.getString("name", "") ?: "")
        }
        set(value) {
            val e = prefs.edit()
            if (value == null) {
                e.remove("base").remove("device").remove("secret").remove("name")
            } else {
                e.putString("base", value.baseUrl).putString("device", value.device)
                    .putString("secret", seal(value.secret)).putString("name", value.name)
            }
            e.apply()
        }

    /** The instance push-to-talk speaks to. */
    var target: String?
        get() = prefs.getString("target", null)
        set(value) = prefs.edit().putString("target", value).apply()

    /** Dictation language, "it" or "en" (§28 always needs one). */
    var language: String
        get() = prefs.getString("language", "it") ?: "it"
        set(value) = prefs.edit().putString("language", value).apply()

    var longestHours: Int
        get() = prefs.getInt("longest_hours", MeetingEnd.DEFAULT_LONGEST_HOURS)
        set(value) = prefs.edit().putInt("longest_hours", value).apply()

    var askOnSilence: Boolean
        get() = prefs.getBoolean("ask_on_silence", true)
        set(value) = prefs.edit().putBoolean("ask_on_silence", value).apply()

    var setupDone: Boolean
        get() = prefs.getBoolean("setup_done", false)
        set(value) = prefs.edit().putBoolean("setup_done", value).apply()

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build())
        return gen.generateKey()
    }

    private fun seal(plain: String): String {
        val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }
        val out = c.iv + c.doFinal(plain.toByteArray())
        return Base64.encodeToString(out, Base64.NO_WRAP)
    }

    private fun open(sealed: String): String {
        val raw = Base64.decode(sealed, Base64.NO_WRAP)
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, raw, 0, 12))
        return String(c.doFinal(raw, 12, raw.size - 12))
    }

    private companion object { const val ALIAS = "shaft-desk-bearer" }
}
