package app.shaft.desk

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** What push-to-talk is doing, for the panel under the button. */
sealed interface Talk {
    data object Idle : Talk
    data object Listening : Talk
    data class Working(val heard: String?, val what: String) : Talk
    data class Reply(val heard: String, val text: String, val done: Boolean) : Talk
    data class Failed(val message: String) : Talk
}

class DeskModel(app: Application) : AndroidViewModel(app) {
    val store = Store(app)
    private val _pairing = MutableStateFlow(store.pairing)
    val pairing: StateFlow<Pairing?> = _pairing

    private val _instances = MutableStateFlow<List<Instance>>(emptyList())
    val instances: StateFlow<List<Instance>> = _instances
    private val _waiting = MutableStateFlow<List<Waiting>>(emptyList())
    val waiting: StateFlow<List<Waiting>> = _waiting
    private val _upcoming = MutableStateFlow<List<Upcoming>>(emptyList())
    val upcoming: StateFlow<List<Upcoming>> = _upcoming
    /** The last failure to reach the Mac, shown until a call succeeds again. */
    private val _offline = MutableStateFlow<String?>(null)
    val offline: StateFlow<String?> = _offline
    private val _target = MutableStateFlow(store.target)
    val target: StateFlow<String?> = _target
    private val _talk = MutableStateFlow<Talk>(Talk.Idle)
    val talk: StateFlow<Talk> = _talk
    private val _busy = MutableStateFlow<Set<String>>(emptySet())
    /** Waiting items with an answer on its way, so their buttons do nothing twice. */
    val busy: StateFlow<Set<String>> = _busy

    /** A newer SHAFT Desk on the Pages feed: (version, APK address), or null. */
    private val _update = MutableStateFlow<Pair<String, String>?>(null)
    val update: StateFlow<Pair<String, String>?> = _update

    private val recorder = PttRecorder()
    private val speaker = Speaker(app)
    private var polling: Job? = null
    private var talking: Job? = null
    private var etagInstances: String? = null
    private var etagWaiting: String? = null

    private fun api() = Api(_pairing.value)

    // -- pairing ----------------------------------------------------------------------------------------------------
    suspend fun pair(link: String): String? = withContext(Dispatchers.IO) {
        val base = PairLink.parse(link, allowLoopbackHttp = BuildConfig.FIXTURE_HTTP) ?: return@withContext "That is not a SHAFT pairing link. " +
            "It starts with https:// and has /pair?t= in it."
        try {
            val p = Api(null, base).pair(link.trim())
            store.pairing = p
            _pairing.value = p
            null
        } catch (e: ApiError) {
            e.message
        } catch (e: Exception) {
            "The Mac did not answer at $base (${e.message}). Is Tailscale on and signed in on this phone?"
        }
    }

    fun unpair() {
        val p = _pairing.value
        viewModelScope.launch(Dispatchers.IO) { runCatching { Api(p).unpair() } }
        store.pairing = null
        _pairing.value = null
        polling?.cancel()
    }

    // -- polling ----------------------------------------------------------------------------------------------------
    fun startPolling() {
        if (polling?.isActive == true || _pairing.value == null) return
        polling = viewModelScope.launch(Dispatchers.IO) {
            var tick = 0
            while (isActive) {
                refresh(upcoming = tick % 15 == 0, waitingToo = tick % 2 == 0)
                if (tick % 15 == 0) Uploads.kick(getApplication())
                if (tick % 900 == 0) checkUpdate()          // once an hour
                tick++
                delay(4_000)
            }
        }
    }

    fun stopPolling() { polling?.cancel(); polling = null }

    private fun refresh(upcoming: Boolean, waitingToo: Boolean) {
        try {
            val api = api()
            val (body, tag) = api.conditional("/instances", etagInstances)
            if (body != null) { _instances.value = Parse.instances(body); etagInstances = tag }
            if (waitingToo) {
                val (w, wtag) = api.conditional("/waiting", etagWaiting)
                if (w != null) { _waiting.value = Parse.waiting(w); etagWaiting = wtag }
            }
            if (upcoming) _upcoming.value = Parse.upcoming(api.get("/meetings/upcoming"))
            _offline.value = null
            val names = _instances.value.map { it.name }
            if (_target.value !in names && names.isNotEmpty()) choose(names.first())
        } catch (e: ApiError) {
            if (e.code == "unpaired") {
                store.pairing = null; _pairing.value = null; polling?.cancel()
            }
            _offline.value = e.message
        } catch (e: Exception) {
            _offline.value = "Cannot reach SHAFT on the Mac: ${e.message ?: e.javaClass.simpleName}"
        }
    }

    private fun checkUpdate() {
        try {
            val r = Api.HTTP.newCall(okhttp3.Request.Builder().url(UPDATE_FEED).build()).execute()
            r.use {
                if (!it.isSuccessful) return
                _update.value = Releases.newer(it.body.string(), BuildConfig.VERSION_CODE)
            }
        } catch (_: Exception) { /* offline: try again next hour */ }
    }

    fun choose(name: String) { store.target = name; _target.value = name }

    // -- waiting: answers and approvals ------------------------------------------------------------------------------
    fun answer(item: Waiting, picked: List<Int>) = act(item.id) {
        api().answer(item.instance!!, item.cid ?: "from", item.file!!, picked, null)
    }

    fun approval(item: Waiting, action: String) = act(item.id) { api().approval(item.id, action) }

    private fun act(id: String, block: () -> Unit) {
        if (id in _busy.value) return
        _busy.value = _busy.value + id
        viewModelScope.launch(Dispatchers.IO) {
            try {
                block()
                _waiting.value = _waiting.value.filterNot { it.id == id }
                etagWaiting = null
            } catch (e: Exception) {
                _offline.value = e.message
            } finally {
                _busy.value = _busy.value - id
            }
        }
    }

    // -- push-to-talk ----------------------------------------------------------------------------------------------
    fun pressTalk() {
        if (_target.value == null) return
        talking?.cancel()
        speaker.stop()
        recorder.start()
        _talk.value = Talk.Listening
        viewModelScope.launch(Dispatchers.IO) { runCatching { api().transcribeWarm() } }
    }

    fun releaseTalk() {
        if (_talk.value != Talk.Listening) return
        val instance = _target.value ?: return
        val wav = recorder.stop()
        if (wav == null) { _talk.value = Talk.Idle; return }
        talking = viewModelScope.launch(Dispatchers.IO) {
            try {
                _talk.value = Talk.Working(null, "Transcribing…")
                val language = store.language
                val heard = api().transcribe(wav, language, instance)
                if (heard.isBlank()) { _talk.value = Talk.Failed("Nothing was heard. Hold the button and speak."); return@launch }
                _talk.value = Talk.Working(heard, "Sending to $instance…")
                api().sendVoice(instance, heard)
                _talk.value = Talk.Working(heard, "$instance is thinking…")
                var answer = ""
                var failure: String? = null
                api().stream(instance) { e ->
                    when (e.type) {
                        "draft" -> _talk.value = Talk.Reply(heard, (e.text ?: ""), false)
                        "status" -> if (_talk.value !is Talk.Reply) _talk.value = Talk.Working(heard, "$instance is working…")
                        "answer" -> answer = e.text ?: ""
                        "end" -> failure = e.failure
                    }
                    isActive
                }
                if (failure != null && answer.isBlank()) { _talk.value = Talk.Failed("$instance: $failure"); return@launch }
                _talk.value = Talk.Reply(heard, answer, true)
                if (answer.isNotBlank()) speak(instance, answer, language)
            } catch (e: ApiError) {
                _talk.value = Talk.Failed(e.message)
            } catch (e: Exception) {
                if (isActive) _talk.value = Talk.Failed("Push-to-talk failed: ${e.message ?: e.javaClass.simpleName}")
            }
        }
    }

    private fun speak(instance: String, text: String, language: String) {
        val (voice, speed) = runCatching { Parse.voice(api().voices(instance), language) }.getOrDefault(Pair(null, 1.0))
        val plain = Spoken.plain(text)
        if (voice != null && voice.startsWith("server:")) {
            try { speaker.speakPcm(api(), voice, plain.take(2000), speed); return } catch (_: Exception) { /* below */ }
        }
        speaker.speakLocal(plain, language, speed)
    }

    fun dismissTalk() { talking?.cancel(); speaker.stop(); _talk.value = Talk.Idle }

    override fun onCleared() { speaker.shutdown() }
}

const val UPDATE_FEED = "https://dgrassi1984.github.io/shaft-app/android.json"

/** The release feed (apps/android/release.sh writes it): a newer build's (version, https APK address), or null. */
object Releases {
    fun newer(body: String, current: Int): Pair<String, String>? = try {
        val r = org.json.JSONObject(body)
        val url = r.getString("url")
        if (r.getInt("build") > current && url.startsWith("https://")) Pair(r.getString("version"), url) else null
    } catch (_: Exception) { null }
}

/** A reply as it is heard: Markdown marks, links and code fences would be read out as symbols. */
object Spoken {
    fun plain(text: String): String = text
        .replace(Regex("```[\\s\\S]*?```"), " ")
        .replace(Regex("\\[([^\\]]+)]\\([^)]+\\)"), "$1")
        .replace(Regex("[*_`#>]+"), "")
        .replace(Regex("[ \\t]+"), " ")
        .trim()
}
