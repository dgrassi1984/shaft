package app.shaft.desk

/** Follows one recording using monotonic milliseconds. Only the longest recording allowed can stop it. */
class MeetingEnd(private val startedMs: Long) {
    sealed interface Question {
        data object Silence : Question
        data class Longest(val stopsAtMs: Long) : Question

        val detail: String
            get() = when (this) {
                Silence -> "Nothing was heard for ten minutes. The recording goes on until you stop it."
                is Longest -> "It reaches the longest recording you allow. It is saved then, unless you continue."
            }

        val keepTitle: String
            get() = if (this is Longest) "Continue 1 Hour" else "Keep Recording"
    }

    var question: Question? = null
        private set

    private var last: Long? = null
    private val levels = ArrayDeque<Pair<Long, Float>>()
    private var listeningSince: Long? = null
    private var keptSilence = false
    private var extendedTo: Long? = null
    private var longestStop: Long? = null

    /** Gaps and failed samples give every wait its whole time again. */
    internal fun restartWaits() {
        listeningSince = null
        longestStop = null
        question = null
    }

    fun sample(levelDb: Float?, longestMs: Long?, askOnSilence: Boolean, nowMs: Long): Boolean {
        last?.let { if (nowMs - it > SAMPLE_GAP || nowMs < it) restartWaits() }
        last = nowMs
        val longest = longestQuestion(longestMs, nowMs)
        val silence = silenceQuestion(if (askOnSilence) levelDb else null, nowMs)
        question = longest ?: silence
        return longest != null && nowMs >= longest.stopsAtMs
    }

    fun keep() {
        when (val current = question) {
            Question.Silence -> keptSilence = true
            is Question.Longest -> {
                extendedTo = current.stopsAtMs + HOUR_MS
                longestStop = null
            }
            null -> {}
        }
        question = null
    }

    private fun longestQuestion(longestMs: Long?, nowMs: Long): Question.Longest? {
        val limit = longestMs?.let { maxOf(startedMs + it, extendedTo ?: Long.MIN_VALUE) }
        if (limit == null || nowMs < limit - LONGEST_LEAD_MS) {
            longestStop = null
            return null
        }
        val stop = longestStop ?: maxOf(limit, nowMs + LONGEST_LEAD_MS)
        longestStop = stop
        return Question.Longest(stop)
    }

    private fun silenceQuestion(level: Float?, nowMs: Long): Question? {
        if (level == null || !level.isFinite()) {
            listeningSince = null
            return null
        }
        if (listeningSince == null) levels.clear()
        val since = listeningSince ?: nowMs
        listeningSince = since
        levels.addLast(nowMs to maxOf(-90f, level))
        while (nowMs - levels.first().first > SILENCE_WINDOW_MS) levels.removeFirst()
        if (nowMs - since < SILENCE_WINDOW_MS) return null
        val sorted = levels.map { it.second }.sorted()
        val spread = sorted[sorted.size * 95 / 100] - sorted[sorted.size * 5 / 100]
        if (spread >= 10f) {
            keptSilence = false
            return null
        }
        return if (keptSilence) null else Question.Silence
    }

    companion object {
        const val HOUR_MS = 3_600_000L
        const val DEFAULT_LONGEST_HOURS = 4
        val longestChoices = listOf(1, 2, 3, 4, 6, 8, 12, 0)
        private const val SILENCE_WINDOW_MS = 600_000L
        private const val LONGEST_LEAD_MS = 600_000L
        private const val SAMPLE_GAP = 30_000L

        fun longestTitle(hours: Int) = when (hours) {
            0 -> "No limit"
            1 -> "1 hour"
            else -> "$hours hours"
        }
    }
}
