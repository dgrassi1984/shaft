package app.shaft.desk

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MeetingEndTest {
    private class Run {
        val watch = MeetingEnd(0)
        var longest: Long? = null
        var askOnSilence = false
        var now = 0L
        val asked = mutableListOf<Pair<MeetingEnd.Question, Long>>()

        fun go(seconds: Int, level: (Int) -> Float? = { null }): Boolean {
            repeat(seconds) { second ->
                now += 1_000
                val before = watch.question
                if (watch.sample(level(second), longest, askOnSilence, now)) return true
                watch.question?.let { if (it != before) asked.add(it to now) }
            }
            return false
        }
    }

    private fun speech(second: Int) = listOf(-62f, -38f, -45f, -58f, -35f)[second % 5]
    private fun room(second: Int) = listOf(-61f, -60f, -62f, -59f)[second % 4]

    @Test
    fun tenMinutesOfAnEmptyRoomAskAndNeverStop() {
        val run = Run()
        run.askOnSilence = true
        assertFalse(run.go(1800, ::speech))
        assertTrue(run.asked.isEmpty())
        assertFalse(run.go(7200, ::room))
        assertEquals(listOf(MeetingEnd.Question.Silence), run.asked.map { it.first })
        assertEquals(MeetingEnd.Question.Silence, run.watch.question)
        assertFalse(run.go(120, ::speech))
        assertNull(run.watch.question)
    }

    @Test
    fun silenceNeedsAWholeWindow() {
        val run = Run()
        run.askOnSilence = true
        assertFalse(run.go(600, ::room))
        assertNull(run.watch.question)
        assertFalse(run.go(1, ::room))
        assertEquals(MeetingEnd.Question.Silence, run.watch.question)
    }

    @Test
    fun aQuestionAnsweredIsAskedAgainOnlyAfterSoundAndSilenceAgain() {
        val run = Run()
        run.askOnSilence = true
        run.go(900, ::room)
        run.watch.keep()
        assertNull(run.watch.question)
        assertFalse(run.go(7200, ::room))
        assertEquals(1, run.asked.size)
        run.go(600, ::speech)
        run.go(1300, ::room)
        assertEquals(2, run.asked.size)
    }

    @Test
    fun aFaintVoiceIsNotSilence() {
        val run = Run()
        run.askOnSilence = true
        assertFalse(run.go(3600) { speech(it) - 20 })
        assertTrue(run.asked.isEmpty())
    }

    @Test
    fun pausedOrUnheardAudioIsNotJudged() {
        val run = Run()
        run.askOnSilence = true
        run.go(3600)
        run.go(500, ::room)
        run.go(5)
        run.go(590, ::room)
        assertTrue(run.asked.isEmpty())
    }

    @Test
    fun theLongestRecordingIsSaidTenMinutesBeforeAndThenStops() {
        val run = Run()
        run.longest = MeetingEnd.HOUR_MS
        assertTrue(run.go(4000))
        assertEquals(listOf(MeetingEnd.Question.Longest(3_600_000) to 3_000_000L), run.asked)
        assertEquals(3_600_000L, run.now)
    }

    @Test
    fun continuingGivesAnHourMoreEachTime() {
        val run = Run()
        run.longest = MeetingEnd.HOUR_MS
        run.go(3100)
        run.watch.keep()
        assertFalse(run.go(3500))
        run.watch.keep()
        assertTrue(run.go(10_000))
        assertEquals(3 * MeetingEnd.HOUR_MS, run.now)
        assertEquals(listOf(3_000_000L, 6_600_000L, 10_200_000L), run.asked.map { it.second })
    }

    @Test
    fun aLimitAlreadyPassedStillGivesItsNotice() {
        val slept = Run()
        slept.longest = MeetingEnd.HOUR_MS
        slept.go(3300)
        slept.now += 7_200_000
        assertFalse(slept.go(600))
        assertTrue(slept.watch.question is MeetingEnd.Question.Longest)
        assertTrue(slept.go(1))

        val lowered = Run()
        lowered.go(5000)
        lowered.longest = MeetingEnd.HOUR_MS
        assertFalse(lowered.go(600))
        assertTrue(lowered.go(1))
    }

    @Test
    fun aSampleGapRestartsSilenceAndLongestWaits() {
        val run = Run()
        run.askOnSilence = true
        run.go(900, ::room)
        run.now += 31_000
        assertFalse(run.go(600, ::room))
        assertNull(run.watch.question)
        assertFalse(run.go(1, ::room))
        assertEquals(MeetingEnd.Question.Silence, run.watch.question)

        run.longest = MeetingEnd.HOUR_MS
        run.go(2000, ::room)
        assertTrue(run.watch.question is MeetingEnd.Question.Longest)
        run.now += 31_000
        assertFalse(run.go(600, ::room))
        assertTrue(run.go(1, ::room))
    }

    @Test
    fun switchingOffTheRulesClearsTheirQuestions() {
        val run = Run()
        run.askOnSilence = true
        run.go(900, ::room)
        run.askOnSilence = false
        run.go(1, ::room)
        assertNull(run.watch.question)
        run.longest = MeetingEnd.HOUR_MS
        run.go(2200)
        assertTrue(run.watch.question is MeetingEnd.Question.Longest)
        run.longest = null
        assertFalse(run.go(7200))
        assertNull(run.watch.question)
    }
}
