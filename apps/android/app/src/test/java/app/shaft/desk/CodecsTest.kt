package app.shaft.desk

import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertArrayEquals
import org.junit.Test

class CodecsTest {
    @Test
    fun wavHeaderIsWhatTranscribeTakes() {
        val pcm = ShortArray(16_000) { (it % 100).toShort() }
        val wav = Wav.encode(pcm, 8_000)
        val b = ByteBuffer.wrap(wav).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals("RIFF", String(wav, 0, 4))
        assertEquals(36 + 16_000, b.getInt(4))
        assertEquals("WAVE", String(wav, 8, 4))
        assertEquals(1, b.getShort(22).toInt())            // mono
        assertEquals(16_000, b.getInt(24))                  // sample rate
        assertEquals(16, b.getShort(34).toInt())            // bits
        assertEquals(16_000, b.getInt(40))                  // only the samples recorded, not the buffer's size
        assertEquals(44 + 16_000, wav.size)
        assertEquals(99, b.getShort(44 + 99 * 2).toInt())
    }

    @Test
    fun sseEventsCommentsAndKeepalives() {
        val p = SseParser()
        val lines = listOf(": reply 3f0c", "", "id: 1", "data: {\"seq\": 1}", "", ": keepalive", "",
            "id: 2", "data: a", "data: b", "")
        val events = lines.mapNotNull { p.line(it) }
        assertEquals(listOf(SseEvent("1", "{\"seq\": 1}"), SseEvent("2", "a\nb")), events)
    }

    @Test
    fun streamEventFields() {
        val e = Parse.streamEvent("{\"seq\": 7, \"type\": \"step_end\", \"reply\": \"ab\", \"answer\": true}")
        assertEquals(7, e.seq); assertEquals("step_end", e.type); assertEquals(true, e.answer)
        val end = Parse.streamEvent("{\"seq\": 9, \"type\": \"end\", \"reply\": \"ab\", \"failure\": null}")
        assertNull(end.failure)
    }

    @Test
    fun chunksCoverTheFileExactlyAndHashMatches() {
        val f = File.createTempFile("desk", ".m4a")
        try {
            val data = ByteArray(5_000_123) { (it * 31).toByte() }
            f.writeBytes(data)
            val size = 2_097_152
            val n = Chunks.count(f.length(), size)
            assertEquals(3, n)
            val joined = (0 until n).map { Chunks.read(f, it, size) }.reduce { a, b -> a + b }
            assertArrayEquals(data, joined)
            val sha = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }
            assertEquals(sha, Chunks.sha256(f))
            assertEquals(0, Chunks.count(0, size))
            assertEquals(1, Chunks.count(size.toLong(), size))
        } finally { f.delete() }
    }

    @Test
    fun pairLinkBaseAndRefusals() {
        val ok = PairLink.parse("  https://mac.tail1234.ts.net:8444/pair?t=Zq3abc-_9 \n")!!
        assertEquals("https://mac.tail1234.ts.net:8444", ok.base)
        assertEquals("https://mac.tail1234.ts.net:8444/pair?t=Zq3abc-_9", ok.link)
        assertNull(PairLink.parse("http://mac.tail1234.ts.net:8444/pair?t=x"))     // never in clear text
        assertNull(PairLink.parse("https://example.com/other"))
        assertNull(PairLink.parse("https://example.com/x/pair?t=abc"))             // the path is /pair, nothing else
        assertNull(PairLink.parse("https://example.com/pair?t="))
        // review 2026-12-17: a prefix check let user info point the link elsewhere
        assertNull(PairLink.parse("https://mac.ts.net@evil.example/pair?t=abc"))
        assertNull(PairLink.parse("http://127.0.0.1:8899@evil.example/pair?t=x", allowLoopbackHttp = true))
        assertNull(PairLink.parse("http://10.0.0.5:8899/pair?t=x", allowLoopbackHttp = true))  // loopback only
        assertEquals("http://127.0.0.1:8899", PairLink.parse("http://127.0.0.1:8899/pair?t=x", allowLoopbackHttp = true)!!.base)
    }

    @Test
    fun replyTextDropsNarrationAndKeepsTheAnswer() {
        fun ev(type: String, text: String? = null, answer: Boolean? = null) = StreamEvent(1, type, "r", text, null, answer)
        val r = ReplyText()
        r.take(ev("draft", "Let me ")); r.take(ev("draft", "look."))
        assertEquals("Let me look.", r.shown)                  // pieces add up, not replace each other
        r.take(ev("step_end", answer = false))
        r.take(ev("draft", "It is sunny."))
        assertEquals("It is sunny.", r.shown)                  // the narration step is gone
        r.take(ev("answer", "It is sunny in Milan."))
        assertEquals("It is sunny in Milan.", r.answer)
    }

    @Test
    fun longAnswersAreSpokenInPiecesAtSentenceEnds() {
        val text = (1..300).joinToString(" ") { "Sentence number $it." }
        val pieces = Spoken.pieces(text, 2000)
        assertEquals(text, pieces.joinToString(" "))
        pieces.forEach { assert(it.length <= 2000) { it.length } ; assert(it.endsWith(".")) }
        assertEquals(listOf("short"), Spoken.pieces("short", 2000))
    }

    @Test
    fun waitingQuestionWithChoices() {
        val body = """{"items": [{"kind": "question", "id": "sq.md", "instance": "ex", "title": "When?",
            "detail": null, "at": null, "until": null, "cid": "from", "key": "sq.md", "file": "q.md",
            "text": "When should I start?", "choices": {"options": [{"label": "Now", "detail": null},
            {"label": "Later", "detail": "Tomorrow"}], "multiple": true}},
            {"kind": "approval", "id": "ab", "instance": "ex", "title": "Create event: Review", "detail": "Mon",
            "at": null, "until": null, "cid": null, "key": null}], "count": 2}"""
        val (q, a) = Parse.waiting(body)
        assertEquals("q.md", q.file); assertEquals("When should I start?", q.text)
        assertEquals(listOf(Choice("Now", null), Choice("Later", "Tomorrow")), q.choices)
        assertEquals(true, q.multiple)
        // an older server, or another kind, has none of the new fields
        assertNull(a.file); assertEquals(emptyList<Choice>(), a.choices)
    }

    @Test
    fun spokenTextDropsMarkdown() {
        assertEquals("Merged the fix, see notes.", Spoken.plain("**Merged** the fix, see [notes](http://x)."))
        assertEquals("Done.", Spoken.plain("Done.\n```\ncode\n```").trim())
    }

    @Test
    fun voiceForLanguage() {
        val body = """{"voices": {"it": {"identifier": "server:zonos:Ginevra", "name": "Ginevra"}, "en": null},
            "speed": 1.2, "proposals": [], "available": {}}"""
        assertEquals(Pair("server:zonos:Ginevra", 1.2), Parse.voice(body, "it"))
        assertEquals(Pair(null, 1.2), Parse.voice(body, "en"))
    }

    @Test
    fun updateOnlyForANewerHttpsBuild() {
        val feed = """{"version": "1.1.0", "build": 120, "url": "https://dgrassi1984.github.io/shaft-app/SHAFT-Desk-1.1.0.apk"}"""
        assertEquals(Pair("1.1.0", "https://dgrassi1984.github.io/shaft-app/SHAFT-Desk-1.1.0.apk"), Releases.newer(feed, 119))
        assertNull(Releases.newer(feed, 120))
        assertNull(Releases.newer(feed.replace("https://", "http://"), 1))
        // review 2026-12-17: the feed may only point at an APK beside itself
        assertNull(Releases.newer(feed.replace("dgrassi1984.github.io/shaft-app", "evil.example"), 1))
        assertNull(Releases.newer(feed.replace("SHAFT-Desk-1.1.0.apk", "../x.apk"), 1))
        assertNull(Releases.newer("not json", 1))
    }

    @Test
    fun replyOutcomeMarksPartialAnswersAsIncomplete() {
        // bug 2026-12-22: an interrupted reply after part of an answer arrived hid the failure behind the partial text
        assertEquals(Talk.Reply("Hi", "Hello.", true, null), replyOutcome("Hi", "ex", "Hello.", ended = true, failure = null))
        assertEquals(
            Talk.Reply("Hi", "Hel", true, "The answer is incomplete: the reply was interrupted or failed."),
            replyOutcome("Hi", "ex", "Hel", ended = true, failure = "interrupted"),
        )
        assertEquals(
            Talk.Reply("Hi", "Hel", true, "You stopped this answer."),
            replyOutcome("Hi", "ex", "Hel", ended = true, failure = "stopped by you"),
        )
        assertEquals(Talk.Failed("ex: model down"), replyOutcome("Hi", "ex", "", ended = true, failure = "model down"))
        assertEquals(
            Talk.Failed("The connection dropped while ex answered: the answer is in the chat."),
            replyOutcome("Hi", "ex", "", ended = false, failure = null),
        )
    }
}
