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
        if (rec != null) {
            runCatching { rec.stop() }
            rec.release()
            val f = file
            val s = started
            if (f != null && s != null && f.length() > 0) {
                Uploads.queue(f, s, OffsetDateTime.now().format(DateTimeFormatter.ISO_OFFSET_DATE_TIME))
            } else {
                f?.delete()
            }
        }
        _state.value = Recording.Off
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
    @Volatile private var running = false
    private var appContext: Context? = null

    fun dir(context: Context): File = File(context.filesDir, "meetings").apply { mkdirs() }

    fun queue(audio: File, started: String, ended: String) {
        File(audio.path.removeSuffix(".m4a") + ".json")
            .writeText(JSONObject().put("started", started).put("ended", ended).toString())
    }

    fun count(context: Context): Int = dir(context).listFiles { f -> f.name.endsWith(".json") }?.size ?: 0

    /** Sends whatever is waiting, on a background thread; one sender at a time. */
    fun kick(context: Context) {
        appContext = context.applicationContext
        _pending.value = count(context)
        synchronized(lock) {
            if (running) return
            running = true
        }
        Thread {
            try {
                sendAll(context.applicationContext)
            } finally {
                synchronized(lock) { running = false }
                _pending.value = count(context)
            }
        }.start()
    }

    private fun sendAll(context: Context) {
        val pairing = Store(context).pairing ?: return
        val api = Api(pairing)
        val device = pairing.name.ifBlank { "android desk" }
        for (meta in dir(context).listFiles { f -> f.name.endsWith(".json") }.orEmpty().sortedBy { it.name }) {
            val audio = File(meta.path.removeSuffix(".json") + ".m4a")
            if (!audio.exists()) { meta.delete(); continue }
            try {
                send(api, audio, meta, device)
                audio.delete(); meta.delete()
                _error.value = null
            } catch (e: Exception) {
                _error.value = "A meeting recording is waiting to upload: ${e.message}"
                return          // the next kick (the screen's minute tick) tries again
            }
            _pending.value = count(context)
        }
    }

    private fun send(api: Api, audio: File, meta: File, device: String) {
        val m = JSONObject(meta.readText())
        var id = m.optString("id").ifEmpty { null }
        var chunkSize = m.optInt("chunk_size", 0)
        var received = emptySet<Int>()
        if (id == null) {
            val (newId, size) = api.meetingCreate(m.getString("started"), m.getString("ended"), device, audio.length())
            id = newId; chunkSize = size
            meta.writeText(m.put("id", id).put("chunk_size", chunkSize).toString())
        } else {
            try {
                val (got, size) = api.meetingReceived(id)
                received = got; chunkSize = size
            } catch (e: ApiError) {
                if (e.code == "refused") {
                    // past uploading: an earlier finish went through and its answer was lost; finish answers again
                    api.meetingFinish(id, audio, Chunks.count(audio.length(), chunkSize))
                    return
                }
                if (e.code != "not_found") throw e
                // the meeting is gone on the server: start it again
                meta.writeText(m.apply { remove("id"); remove("chunk_size") }.toString())
                return send(api, audio, meta, device)
            }
        }
        val chunks = Chunks.count(audio.length(), chunkSize)
        for (i in 0 until chunks) {
            if (i in received) continue
            api.meetingChunk(id, i, Chunks.read(audio, i, chunkSize))
        }
        api.meetingFinish(id, audio, chunks)
    }
}
