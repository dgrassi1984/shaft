package app.shaft.desk

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Test

class MeetingsTest {
    @Test
    fun dayListingIsDistinguishedFromAnOlderServer() {
        val old = """{"events":[{"key":"a","title":"Review","start":"2026-12-04T09:00:00+01:00",
            "end":"2026-12-04T10:00:00+01:00"}]}"""
        val day = old.dropLast(1) + ""","until":"2026-12-05T00:00:00+01:00"}"""
        assertEquals(false, Parse.upcoming(old).today)
        assertEquals(true, Parse.upcoming(day).today)
        assertEquals(Parse.upcoming(old).events, Parse.upcoming(day).events)
        assertEquals("a", Parse.upcoming(day).events.single().key)
    }

    @Test
    fun onlyMeetingsWithValidTimesAndEndsAfterNowRemain() {
        val now = Instant.parse("2026-10-25T01:05:00Z")
        val start = "2026-10-25T00:00:00+02:00"
        val underway = Upcoming("a", "Review", start, "2026-10-25T02:10:00+01:00")
        val ended = Upcoming("b", "Review", start, "2026-10-25T02:55:00+02:00")
        val endingNow = Upcoming("c", "Review", start, "2026-10-25T02:05:00+01:00")
        val future = Upcoming("d", "Review", "2026-10-25T03:00:00+01:00", "2026-10-25T03:30:00+01:00")
        val badStart = Upcoming("e", "Review", "bad", future.end)
        val badEnd = Upcoming("f", "Review", start, "bad")
        val events = listOf(underway, ended, endingNow, future, badStart, badEnd)
        assertEquals(listOf(underway, future), remainingMeetings(events, now))
        assertEquals(listOf(future), remainingMeetings(events, Instant.parse("2026-10-25T01:10:00Z")))
    }

    @Test
    fun rowsFitWithSpaceForTheMoreLine() {
        val heights = listOf(20, 25, 20)
        assertEquals(MeetingRowFit(0, false), fitMeetingRows(heights, 20, 19))
        assertEquals(MeetingRowFit(0, true), fitMeetingRows(heights, 20, 20))
        assertEquals(MeetingRowFit(3, false), fitMeetingRows(heights, 20, 65))
        assertEquals(MeetingRowFit(1, true), fitMeetingRows(heights, 20, 64))
        assertEquals(MeetingRowFit(2, true), fitMeetingRows(listOf(20, 20, 20, 20), 20, 60))
        assertEquals(MeetingRowFit(0, false), fitMeetingRows(emptyList(), 20, 0))
    }
}
