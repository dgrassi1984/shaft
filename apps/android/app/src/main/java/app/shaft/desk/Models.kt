package app.shaft.desk

import java.time.Instant
import java.time.OffsetDateTime
import java.time.format.DateTimeParseException
import org.json.JSONArray
import org.json.JSONObject

/** One instance row of GET /app/v1/instances (§3), the fields the desk shows. */
data class Instance(
    val name: String,
    val state: String,
    val since: String,
    val now: String?,
    val next: String?,
    val line: String,
    val unread: Boolean,
    val replying: Boolean,
)

data class Choice(val label: String, val detail: String?)

/** One item of GET /app/v1/waiting (§24.1). */
data class Waiting(
    val kind: String,
    val id: String,
    val instance: String?,
    val title: String,
    val detail: String?,
    val cid: String?,
    val file: String?,
    val text: String?,
    val choices: List<Choice>,
    val multiple: Boolean,
)

/** One event of GET /app/v1/meetings/upcoming (§20.7). */
data class Upcoming(val key: String, val title: String, val start: String, val end: String) {
    val startInstant = parseInstant(start)
    val endInstant = parseInstant(end)
}

private fun parseInstant(iso: String): Instant? = try {
    OffsetDateTime.parse(iso).toInstant()
} catch (_: DateTimeParseException) { null }

/** `today`: the server lists the whole day (it sent `until`); an older one lists the next 30 minutes. */
data class UpcomingListing(val events: List<Upcoming> = emptyList(), val today: Boolean = false)

fun remainingMeetings(events: List<Upcoming>, now: Instant): List<Upcoming> =
    events.filter { it.startInstant != null && it.endInstant?.isAfter(now) == true }

data class MeetingRowFit(val visible: Int, val showMore: Boolean)

fun fitMeetingRows(heights: List<Int>, moreHeight: Int, available: Int): MeetingRowFit {
    if (heights.sum() <= available) return MeetingRowFit(heights.size, false)
    if (moreHeight > available) return MeetingRowFit(0, false)
    var left = available - moreHeight
    var visible = 0
    for (height in heights) {
        if (height > left) break
        left -= height
        visible++
    }
    return MeetingRowFit(visible, true)
}

/** One event of the reply stream (§6.1). */
data class StreamEvent(val seq: Int, val type: String, val reply: String, val text: String?, val failure: String?,
                       val answer: Boolean?)

private fun JSONObject.str(key: String): String? = if (isNull(key) || !has(key)) null else optString(key)

object Parse {
    fun instances(body: String): List<Instance> {
        val rows = JSONObject(body).optJSONArray("instances") ?: JSONArray()
        return (0 until rows.length()).map { i ->
            val r = rows.getJSONObject(i)
            val brief = r.optJSONObject("brief")
            Instance(
                name = r.getString("name"),
                state = r.optString("state", "?"),
                since = r.optString("since", ""),
                now = brief?.str("now"),
                next = brief?.str("next"),
                line = r.optString("line", ""),
                unread = r.optBoolean("unread", false),
                replying = r.optBoolean("replying", false),
            )
        }
    }

    fun waiting(body: String): List<Waiting> {
        val rows = JSONObject(body).optJSONArray("items") ?: JSONArray()
        return (0 until rows.length()).map { i ->
            val r = rows.getJSONObject(i)
            val choices = r.optJSONObject("choices")
            val options = choices?.optJSONArray("options") ?: JSONArray()
            Waiting(
                kind = r.getString("kind"),
                id = r.getString("id"),
                instance = r.str("instance"),
                title = r.optString("title", ""),
                detail = r.str("detail"),
                cid = r.str("cid"),
                file = r.str("file"),
                text = r.str("text"),
                choices = (0 until options.length()).map { j ->
                    val o = options.getJSONObject(j)
                    Choice(o.optString("label"), o.str("detail"))
                },
                multiple = choices?.optBoolean("multiple", false) ?: false,
            )
        }
    }

    fun upcoming(body: String): UpcomingListing {
        val root = JSONObject(body)
        val rows = root.optJSONArray("events") ?: JSONArray()
        val events = (0 until rows.length()).mapNotNull { i ->
            val r = rows.optJSONObject(i) ?: return@mapNotNull null
            Upcoming(r.optString("key"), r.optString("title"), r.optString("start"), r.optString("end"))
        }
        return UpcomingListing(events, root.has("until"))
    }

    fun streamEvent(data: String): StreamEvent {
        val r = JSONObject(data)
        return StreamEvent(
            seq = r.optInt("seq"),
            type = r.optString("type"),
            reply = r.optString("reply"),
            text = r.str("text"),
            failure = r.str("failure"),
            answer = if (r.has("answer") && !r.isNull("answer")) r.optBoolean("answer") else null,
        )
    }

    /** The instance's voice for `language` ("it"/"en") from GET /app/v1/voices/<n> (§17), and its speed. */
    fun voice(body: String, language: String): Pair<String?, Double> {
        val r = JSONObject(body)
        val v = r.optJSONObject("voices")?.optJSONObject(language)
        return Pair(v?.str("identifier"), r.optDouble("speed", 1.0))
    }

    /** `{"error": {"code", "message"}}` (§1.5), or null for another body. */
    fun error(body: String): Pair<String, String>? = try {
        val e = JSONObject(body).getJSONObject("error")
        Pair(e.optString("code"), e.optString("message"))
    } catch (_: Exception) {
        null
    }
}
