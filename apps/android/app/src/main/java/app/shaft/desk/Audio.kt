package app.shaft.desk

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.speech.tts.TextToSpeech
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/** Push-to-talk capture: 16 kHz mono 16-bit, as long as the button is held (at most 120 s, §28's limit). */
class PttRecorder {
    private val running = AtomicBoolean(false)
    private var worker: Thread? = null
    private var samples = ShortArray(RATE * 2)
    private var count = 0

    @SuppressLint("MissingPermission")    // the screen asks for the microphone before it offers the button
    fun start() {
        if (!running.compareAndSet(false, true)) return
        count = 0
        val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(min, RATE))
        worker = thread(name = "ptt") {
            val buf = ShortArray(RATE / 10)
            try {
                rec.startRecording()
                while (running.get() && count < RATE * MAX_S) {
                    val n = rec.read(buf, 0, buf.size)
                    if (n <= 0) continue
                    if (count + n > samples.size) samples = samples.copyOf(maxOf(samples.size * 2, count + n))
                    System.arraycopy(buf, 0, samples, count, n)
                    count += n
                }
            } finally {
                rec.stop(); rec.release()
            }
        }
    }

    /** Stops and returns the clip as WAV, or null when it is under 0.2 s (§28 refuses those). */
    fun stop(): ByteArray? {
        running.set(false)
        val w = worker ?: return null
        worker = null
        w.join(2000)
        if (w.isAlive) return null          // a read still blocked: its samples may still change, so none are sent
        if (Wav.seconds(count) < 0.3) return null
        return Wav.encode(samples, count, RATE)
    }

    companion object {
        const val RATE = 16_000
        const val MAX_S = 120
    }
}

/** Speaks a reply: the instance's server voice when it has one (§6.3), else the phone's own voice. */
class Speaker(context: Context) {
    private var ready = false
    private val tts = TextToSpeech(context.applicationContext) { ready = it == TextToSpeech.SUCCESS }
    @Volatile private var track: AudioTrack? = null

    @Volatile private var stopped = false

    /** Plays the server's speech as it streams; `stop()` ends it, closing the request too. */
    fun speakPcm(api: Api, voice: String, text: String, speed: Double) {
        stopped = false
        var t: AudioTrack? = null
        try {
            api.speech(voice, text) { rate, chunk, n ->
                if (stopped) throw java.io.InterruptedIOException("stopped")      // closes the response
                val tr = t ?: AudioTrack.Builder()
                    .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ASSISTANT)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                    .setAudioFormat(AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(rate).setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                    .setTransferMode(AudioTrack.MODE_STREAM)
                    .setBufferSizeInBytes(rate)       // half a second
                    .build().also {
                        it.playbackParams = it.playbackParams.setSpeed(speed.toFloat())
                        it.play(); t = it; track = it
                    }
                tr.write(chunk, 0, n)
            }
            t?.let { tr ->
                // let what is buffered play out before releasing
                if (!stopped) Thread.sleep(600)
                tr.stop()
            }
        } catch (e: java.io.InterruptedIOException) {
            if (!stopped) throw e
        } finally {
            t?.release()
            track = null
        }
    }

    fun speakLocal(text: String, language: String, speed: Double) {
        if (!ready) return
        tts.language = if (language == "it") Locale.ITALIAN else Locale.ENGLISH
        tts.setSpeechRate(speed.toFloat())
        tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "reply")
    }

    fun stop() {
        stopped = true          // the writer sees it at its next piece and releases the track itself
        tts.stop()
        track?.let { runCatching { it.pause(); it.flush() } }
    }

    fun shutdown() { tts.shutdown() }
}
