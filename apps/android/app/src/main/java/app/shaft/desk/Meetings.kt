package app.shaft.desk

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.MediaRecorder
import android.os.Build
import android.os.IBinder
import java.io.File
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONObject

/**
 * Records a meeting at the desk: a foreground service of type microphone (Android lets the microphone run with the
 * screen off only that way, with its notification on screen). AAC in .m4a; when it stops, the file is queued for
 * Uploads and sent as SHAFT's other apps send meetings (§20), resumable chunk by chunk.
 */
class MeetingService : Service() {
    private var recorder: MediaRecorder? = null
    private var file: File? = null
    private var started: String? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            STOP -> stopRecording()
            else -> startRecording()
        }
        return START_NOT_STICKY
    }

    private fun startRecording() {
        if (recorder != null) return
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Meeting recording", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE)
        val stop = PendingIntent.getService(this, 1, Intent(this, MeetingService::class.java).setAction(STOP),
            PendingIntent.FLAG_IMMUTABLE)
        val n = Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.presence_audio_online)
            .setContentTitle("Recording a meeting")
            .setContentText("SHAFT Desk is recording with this phone's microphone.")
            .setOngoing(true).setContentIntent(open)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .build()
        if (Build.VERSION.SDK_INT >= 30) {
            startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(1, n)
        }
        val now = OffsetDateTime.now()
        val dir = Uploads.dir(this)
        val f = File(dir, "meeting-${now.format(STAMP)}.m4a")
        val rec = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(this) else @Suppress("DEPRECATION") MediaRecorder()
        try {
            rec.setAudioSource(MediaRecorder.AudioSource.MIC)
            rec.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            rec.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            rec.setAudioChannels(1)
            rec.setAudioSamplingRate(48_000)
            rec.setAudioEncodingBitRate(96_000)
            rec.setOutputFile(f.absolutePath)
            rec.prepare()
            rec.start()
        } catch (e: Exception) {
            rec.release()
            _state.value = Recording.Failed("The microphone could not start: ${e.message}")
            stopForeground(STOP_FOREGROUND_REMOVE); stopSelf()
            return
        }
        recorder = rec; file = f; started = now.format(DateTimeFormatter.ISO_OFFSET_DATE_TIME)
        _state.value = Recording.On(System.currentTimeMillis())
    }

    private fun stopRecording() {
        val rec = recorder
        recorder = null
        var outcome: Recording = Recording.Off
        if (rec != null) {
            // stop() throws when no valid audio arrived (a press of Stop right after Record): that file is broken
            val ok = runCatching { rec.stop() }.isSuccess
            rec.release()
            val f = file
            val s = started
            val pairing = Store(this).pairing
            if (ok && f != null && s != null && f.length() > 0 && pairing != null) {
                Uploads.queue(f, s, OffsetDateTime.now().format(DateTimeFormatter.ISO_OFFSET_DATE_TIME), pairing)
            } else {
                f?.delete()
                if (!ok) outcome = Recording.Failed("The recording was too short to keep.")
            }
        }
        _state.value = outcome
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        Uploads.kick(this)
    }

    override fun onDestroy() {
        if (recorder != null) stopRecording()
        super.onDestroy()
    }

    sealed interface Recording {
        data object Off : Recording
        data class On(val sinceMs: Long) : Recording
        data class Failed(val message: String) : Recording
    }

    companion object {
        private const val CHANNEL = "meeting"
        const val STOP = "stop"
        private val STAMP = DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss")
        private val _state = MutableStateFlow<Recording>(Recording.Off)
        val state: StateFlow<Recording> = _state

        fun start(context: Context) {
            context.startForegroundService(Intent(context, MeetingService::class.java))
        }

        fun stop(context: Context) {
            context.startService(Intent(context, MeetingService::class.java).setAction(STOP))
        }
    }
}

/**
 * Finished recordings waiting to reach the Mac. Each `<name>.m4a` has a `<name>.json` beside it with its times and,
 * once created on the server, its meeting id: a restart, a dropped connection or a Mac asleep resumes where it was.
 */
object Uploads {
    private val lock = Any()
    private val _pending = MutableStateFlow(0)
    val pending: StateFlow<Int> = _pending
    private val _error = MutableStateFlow<String?>(null)
    val error: StateFlow<String?> = _error
    private var running = false
    private var again = false

    fun dir(context: Context): File = File(context.filesDir, "meetings").apply { mkdirs() }

    /**
     * Queues a finished recording for the Mac it was recorded for: the pairing's server and device are written beside
     * it, and it is sent only there. After an unpair or a pairing to another Mac it waits, said on screen; it never
     * goes to a server the operator did not record it for.
     */
    fun queue(audio: File, started: String, ended: String, pairing: Pairing) {
        write(sidecar(audio), JSONObject().put("started", started).put("ended", ended)
            .put("base", pairing.baseUrl).put("device", pairing.device))
    }

    private fun sidecar(audio: File) = File(audio.path.removeSuffix(".m4a") + ".json")

    /** Written whole or not at all: a crash mid-write leaves the previous sidecar, never half of one. */
    private fun write(meta: File, json: JSONObject) {
        val tmp = File(meta.path + ".tmp")
        tmp.writeText(json.toString())
        if (!tmp.renameTo(meta)) { tmp.delete(); throw java.io.IOException("cannot save ${meta.name}") }
    }

    fun count(context: Context): Int = dir(context).listFiles { f -> f.name.endsWith(".json") }?.size ?: 0

    /** Sends whatever is waiting, on a background thread; one sender at a time, and a kick during a pass runs another. */
    fun kick(context: Context) {
        val app = context.applicationContext
        _pending.value = count(app)
        synchronized(lock) {
            if (running) { again = true; return }
            running = true
        }
        Thread {
            while (true) {
                try { sendAll(app) } catch (_: Exception) { /* said in error */ }
                synchronized(lock) {
                    if (!again) { running = false; _pending.value = count(app); return@Thread }
                    again = false
                }
            }
        }.start()
    }

    private fun sendAll(context: Context) {
        val pairing = Store(context).pairing
        val name = pairing?.name
        val device = if (!name.isNullOrBlank() && !name.equals("iphone", ignoreCase = true)) {
            "Android desk ($name)"
        } else {
            "Android desk"
        }
        var elsewhere = 0
        var problem: String? = null
        for (meta in dir(context).listFiles { f -> f.name.endsWith(".json") }.orEmpty().sortedBy { it.name }) {
            val audio = File(meta.path.removeSuffix(".json") + ".m4a")
            if (!audio.exists()) { meta.delete(); continue }
            val m = try { JSONObject(meta.readText()) } catch (_: Exception) {
                problem = "A recording's upload record is damaged (${meta.name}): it is kept on the phone."
                continue                                     // one bad record never holds the others back
            }
            if (pairing == null || m.optString("base") != pairing.baseUrl || m.optString("device") != pairing.device) {
                elsewhere++; continue
            }
            try {
                send(Api(pairing), audio, meta, m, device)
                audio.delete(); meta.delete()
            } catch (e: Exception) {
                problem = "A meeting recording is waiting to upload: ${e.message}"
                break               // the Mac is unreachable: the next kick (the screen's minute tick) tries again
            }
            _pending.value = count(context)
        }
        if (problem == null && elsewhere > 0) {
            problem = "$elsewhere recording${if (elsewhere > 1) "s were" else " was"} made for another pairing " +
                "and stay on the phone until that Mac is paired again."
        }
        _error.value = problem
    }

    private fun send(api: Api, audio: File, meta: File, m: JSONObject, device: String) {
        var id = m.optString("id").ifEmpty { null }
        var chunkSize = m.optInt("chunk_size", 0)
        var received = emptySet<Int>()
        if (id == null) {
            val (newId, size) = api.meetingCreate(m.getString("started"), m.getString("ended"), device, audio.length())
            id = newId; chunkSize = size
            write(meta, m.put("id", id).put("chunk_size", chunkSize))
        } else {
            try {
                val (got, size) = api.meetingReceived(id)
                received = got; chunkSize = size
            } catch (e: ApiError) {
                if (e.code != "not_found") throw e
                // the meeting is gone on this same server (deleted there): start it again
                m.remove("id"); m.remove("chunk_size")
                write(meta, m)
                return send(api, audio, meta, m, device)
            }
        }
        val chunks = Chunks.count(audio.length(), chunkSize)
        for (i in 0 until chunks) {
            if (i in received) continue
            api.meetingChunk(id, i, Chunks.read(audio, i, chunkSize))
        }
        // a finish whose answer was lost is repeated: the server answers the same request with the meeting (§20.3)
        api.meetingFinish(id, audio, chunks)
    }
}
