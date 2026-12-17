package app.shaft.desk

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.InputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest

/** A 16-bit mono PCM WAV, what POST /app/v1/transcribe takes (16 kHz, mono, 16-bit, 0.2 to 120 s). */
object Wav {
    fun encode(pcm: ShortArray, count: Int = pcm.size, sampleRate: Int = 16_000): ByteArray {
        val dataBytes = count * 2
        val buf = ByteBuffer.allocate(44 + dataBytes).order(ByteOrder.LITTLE_ENDIAN)
        buf.put("RIFF".toByteArray(Charsets.US_ASCII)).putInt(36 + dataBytes)
        buf.put("WAVE".toByteArray(Charsets.US_ASCII))
        buf.put("fmt ".toByteArray(Charsets.US_ASCII)).putInt(16)
        buf.putShort(1).putShort(1)                       // PCM, mono
        buf.putInt(sampleRate).putInt(sampleRate * 2)     // byte rate
        buf.putShort(2).putShort(16)                      // block align, bits
        buf.put("data".toByteArray(Charsets.US_ASCII)).putInt(dataBytes)
        for (i in 0 until count) buf.putShort(pcm[i])
        return buf.array()
    }

    fun seconds(count: Int, sampleRate: Int = 16_000): Double = count.toDouble() / sampleRate
}

/** One Server-Sent Event (§6.1): its id and its one data line. */
data class SseEvent(val id: String?, val data: String)

/**
 * Server-Sent Events, line by line: `id:` and `data:` fields, comments (`:`) skipped, an event ends at a blank line.
 * Data lines of one event are joined with "\n", as the spec says.
 */
class SseParser {
    private var id: String? = null
    private val data = StringBuilder()
    private var hasData = false

    /** Feed one line (without its line break); returns the event the line completed, if any. */
    fun line(raw: String): SseEvent? {
        val line = raw.removeSuffix("\r")
        if (line.isEmpty()) {
            if (!hasData) { id = null; return null }
            val event = SseEvent(id, data.toString())
            id = null; data.setLength(0); hasData = false
            return event
        }
        if (line.startsWith(":")) return null
        val colon = line.indexOf(':')
        val field = if (colon < 0) line else line.substring(0, colon)
        var value = if (colon < 0) "" else line.substring(colon + 1)
        if (value.startsWith(" ")) value = value.substring(1)
        when (field) {
            "id" -> id = value
            "data" -> {
                if (hasData) data.append('\n')
                data.append(value); hasData = true
            }
        }
        return null
    }
}

/** How a finished recording is sent (§20.2, §20.3): chunks of at most `chunkSize` bytes, then its size and SHA-256. */
object Chunks {
    fun count(size: Long, chunkSize: Int): Int = if (size <= 0) 0 else ((size + chunkSize - 1) / chunkSize).toInt()

    fun read(file: File, index: Int, chunkSize: Int): ByteArray {
        file.inputStream().use { input ->
            input.skipFully(index.toLong() * chunkSize)
            val out = ByteArrayOutputStream(chunkSize)
            val buf = ByteArray(64 * 1024)
            var left = chunkSize
            while (left > 0) {
                val n = input.read(buf, 0, minOf(buf.size, left))
                if (n < 0) break
                out.write(buf, 0, n); left -= n
            }
            return out.toByteArray()
        }
    }

    fun sha256(file: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buf = ByteArray(256 * 1024)
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                md.update(buf, 0, n)
            }
        }
        return md.digest().joinToString("") { "%02x".format(it) }
    }

    private fun InputStream.skipFully(n: Long) {
        var left = n
        while (left > 0) {
            val s = skip(left)
            if (s <= 0) {
                if (read() < 0) return
                left -= 1
            } else left -= s
        }
    }
}
