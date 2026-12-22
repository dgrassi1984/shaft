package app.shaft.desk

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** What push-to-talk is doing, for the panel under the button. */
sealed interface Talk {
    data object Idle : Talk
    data object Listening : Talk
    data class Working(val heard: String?, val what: String) : Talk
    data class Reply(val heard: String, val text: String, val done: Boolean, val incomplete: String? = null) : Talk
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
    private val _upcoming = MutableStateFlow(UpcomingListing())
    val upcoming: StateFlow<UpcomingListing> = _upcoming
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

    private val speaker = Speaker(app)
    private var polling: Job? = null
    private var talking: Job? = null
    private var etagInstances: String? = null
    private var etagWaiting: String? = null

    private fun api() = Api(_pairing.value)

    // -- pairing ----------------------------------------------------------------------------------------------------
    suspend fun pair(link: String): String? = withContext(Dispatchers.IO) {
        val parsed = PairLink.parse(link, allowLoopbackHttp = BuildConfig.FIXTURE_HTTP)
            ?: return@withContext "That is not a SHAFT pairing link: it is https://<your Mac>…/pair?t=…, " +
                "as SHAFT on the Mac shows it."
        try {
            val p = Api(null, parsed.base).pair(parsed.link)
            store.pairing = p
            _pairing.value = p
            null
        } catch (e: ApiError) {
            e.message
        } catch (e: Exception) {
            "The Mac did not answer at ${parsed.base} (${e.message}). Is Tailscale on and signed in on this phone?"
        }
    }

    fun unpair() {
        val p = _pairing.value
        viewModelScope.launch(Dispatchers.IO) { runCatching { Api(p).unpair() } }
        forget(p)
    }

    /** Drops `p` if it is still the pairing in use: a late answer for an older pairing never touches a newer one. */
    private fun forget(p: Pairing?) {
        synchronized(this) {
            if (_pairing.value != p) return
            store.pairing = null
            _pairing.value = null
        }
        polling?.cancel()
        _instances.value = emptyList(); _waiting.value = emptyList(); _upcoming.value = UpcomingListing()
        etagInstances = null; etagWaiting = null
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
        val p = _pairing.value ?: return
        val current = { _pairing.value == p }           // what a late answer may still publish
        try {
            val api = Api(p)
            val (body, tag) = api.conditional("/instances", etagInstances)
            if (body != null && current()) { _instances.value = Parse.instances(body); etagInstances = tag }
            if (waitingToo) {
                val (w, wtag) = api.conditional("/waiting", etagWaiting)
                if (w != null && current()) { _waiting.value = Parse.waiting(w); etagWaiting = wtag }
            }
            if (upcoming) Parse.upcoming(api.get("/meetings/upcoming?until=today"))
                .let { if (current()) _upcoming.value = it }
            if (!current()) return
            _offline.value = null
            val names = _instances.value.map { it.name }
            if (_target.value !in names && names.isNotEmpty()) choose(names.first())
        } catch (e: ApiError) {
            if (!current()) return
            if (e.code == "unpaired") forget(p)
            _offline.value = e.message
        } catch (e: Exception) {
            if (current()) _offline.value = "Cannot reach SHAFT on the Mac: ${e.message ?: e.javaClass.simpleName}"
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
        null
    }

    /** The server answers 200 with state "failed" when Google refused the change (§24): that is said, not hidden. */
    fun approval(item: Waiting, action: String) = act(item.id) {
        val row = org.json.JSONObject(api().approval(item.id, action)).optJSONObject("approval")
        if (row?.optString("state") == "failed") "Calendar change failed: ${row.optString("result")}" else null
    }

    private fun act(id: String, block: () -> String?) {
        var taken = false
        _busy.update { if (id in it) it else { taken = true; it + id } }
        if (!taken) return
        viewModelScope.launch(Dispatchers.IO) {
            try {
                val problem = block()
                _waiting.update { rows -> rows.filterNot { it.id == id } }
                etagWaiting = null
                problem?.let { _offline.value = it }
            } catch (e: Exception) {
                _offline.value = e.message
            } finally {
                _busy.update { it - id }
            }
        }
    }

    // -- push-to-talk ----------------------------------------------------------------------------------------------
    /** Each press is a turn of its own: a late step of an older turn (dismissed, or replaced) changes nothing. */
    private val turn = AtomicInteger(0)
    private var recorder: PttRecorder? = null

    fun pressTalk() {
        if (_target.value == null) return
        val mine = turn.incrementAndGet()
        talking?.cancel()
        speaker.stop()
        recorder?.stop()
        recorder = PttRecorder().also { it.start() }      // a fresh buffer: a stuck old read never writes into it
        _talk.value = Talk.Listening
        viewModelScope.launch {
            delay(PttRecorder.MAX_S * 1_000L)
            if (turn.get() == mine && _talk.value == Talk.Listening) releaseTalk()
        }
        viewModelScope.launch(Dispatchers.IO) { runCatching { api().transcribeWarm() } }
    }

    /** Stops listening and drops the recording. */
    fun cancelTalk() {
        if (_talk.value != Talk.Listening) return
        turn.incrementAndGet()
        recorder?.stop(); recorder = null
        _talk.value = Talk.Idle
    }

    fun releaseTalk() {
        if (_talk.value != Talk.Listening) return
        val instance = _target.value ?: return
        val wav = recorder?.stop()
        recorder = null
        if (wav == null) { _talk.value = Talk.Idle; return }
        val mine = turn.get()
        fun show(t: Talk) { if (turn.get() == mine) _talk.value = t }
        fun live() = turn.get() == mine
        show(Talk.Working(null, "Transcribing…"))
        talking = viewModelScope.launch(Dispatchers.IO) {
            try {
                val language = store.language
                val heard = api().transcribe(wav, language, instance)
                if (!live()) return@launch                      // dismissed while it was transcribing: never sent
                if (heard.isBlank()) { show(Talk.Failed("Nothing was heard. Tap, speak, then tap again.")); return@launch }
                show(Talk.Working(heard, "Sending to $instance…"))
                api().sendVoice(instance, heard)
                show(Talk.Working(heard, "$instance is thinking…"))
                val reply = ReplyText()
                var ended = false
                var failure: String? = null
                try {
                    api().stream(instance) { e ->
                        reply.take(e)
                        when (e.type) {
                            "draft" -> show(Talk.Reply(heard, reply.shown, false))
                            "status" -> if (reply.shown.isEmpty()) show(Talk.Working(heard, "$instance is working…"))
                            "end" -> { ended = true; failure = e.failure }
                        }
                        live()
                    }
                } catch (e: ApiError) {
                    if (e.code != "not_replying") throw e        // the reply ended before the stream opened (§6.1)
                    show(Talk.Reply(heard, "$instance answered already: the answer is in the chat.", true))
                    return@launch
                }
                if (!live()) return@launch
                val answer = reply.answer
                val outcome = replyOutcome(heard, instance, answer, ended, failure)
                show(outcome)
                if (outcome is Talk.Reply && answer.isNotBlank()) speak(instance, answer, language) { live() }
            } catch (e: ApiError) {
                show(Talk.Failed(e.message))
            } catch (e: Exception) {
                if (isActive) show(Talk.Failed("Push-to-talk failed: ${e.message ?: e.javaClass.simpleName}"))
            }
        }
    }

    private fun speak(instance: String, text: String, language: String, live: () -> Boolean) {
        val (voice, speed) = runCatching { Parse.voice(api().voices(instance), language) }.getOrDefault(Pair(null, 1.0))
        val plain = Spoken.plain(text)
        if (voice != null && voice.startsWith("server:")) {
            try {
                // §6.3 takes 2000 characters a request: a longer answer goes in pieces, at sentence ends
                for (piece in Spoken.pieces(plain, 2000)) {
                    if (!live()) return
                    speaker.speakPcm(api(), voice, piece, speed)
                }
                return
            } catch (_: Exception) { if (!live()) return }
        }
        if (live()) speaker.speakLocal(plain, language, speed)
    }

    fun dismissTalk() {
        turn.incrementAndGet()
        talking?.cancel(); speaker.stop(); _talk.value = Talk.Idle
    }

    override fun onCleared() { recorder?.stop(); speaker.shutdown() }
}

/** What [DeskModel.releaseTalk] shows at the end of a reply. */
internal fun replyOutcome(heard: String, instance: String, answer: String, ended: Boolean, failure: String?): Talk =
    when {
        !ended && answer.isBlank() ->
            Talk.Failed("The connection dropped while $instance answered: the answer is in the chat.")
        failure != null && answer.isBlank() -> Talk.Failed("$instance: $failure")
        else -> {
            val incomplete = when (failure) {
                null -> null
                "stopped by you" -> "You stopped this answer."
                else -> "The answer is incomplete: the reply was interrupted or failed."
            }
            Talk.Reply(heard, answer, true, incomplete)
        }
    }

/** The reply's text from its stream events (§6.1): drafts add up within a step; a step that went on to tools was
 * narration and is dropped; `answer` is the reply as the chat keeps it. */
class ReplyText {
    private val step = StringBuilder()
    var shown = ""; private set
    var answer = ""; private set

    fun take(e: StreamEvent) {
        when (e.type) {
            "draft" -> { step.append(e.text ?: ""); shown = step.toString() }
            "step_end" -> if (e.answer == false) step.setLength(0)
            "answer" -> { answer = e.text ?: ""; shown = answer }
        }
    }
}

const val UPDATE_BASE = "https://dgrassi1984.github.io/shaft-app/"
const val UPDATE_FEED = UPDATE_BASE + "android.json"

/** The release feed (apps/android/release.sh writes it): a newer build's (version, https APK address), or null. */
object Releases {
    fun newer(body: String, current: Int): Pair<String, String>? = try {
        val r = org.json.JSONObject(body)
        val url = r.getString("url")
        // only an APK beside the feed itself: a feed that names another address is not followed
        if (r.getInt("build") > current && url.startsWith(UPDATE_BASE) && url.endsWith(".apk") && !url.contains(".."))
            Pair(r.getString("version"), url) else null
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

    /** Text cut into pieces of at most `max` characters, at a sentence end where there is one. */
    fun pieces(text: String, max: Int): List<String> {
        val out = mutableListOf<String>()
        var rest = text.trim()
        while (rest.length > max) {
            val window = rest.substring(0, max)
            val cut = maxOf(window.lastIndexOf(". "), window.lastIndexOf("? "), window.lastIndexOf("! "),
                window.lastIndexOf('\n')).let { if (it < max / 2) window.lastIndexOf(' ') else it + 1 }
                .let { if (it <= 0) max else it }
            out += rest.substring(0, cut).trim()
            rest = rest.substring(cut).trim()
        }
        if (rest.isNotEmpty()) out += rest
        return out
    }
}
