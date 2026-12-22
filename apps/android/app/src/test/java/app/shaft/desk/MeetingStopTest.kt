package app.shaft.desk

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MeetingStopTest {
    @Test
    fun aRecordingClosedProperlyIsKept() {
        assertTrue(shouldQueueRecording(true, 1_000, 100))
    }

    @Test
    fun aRecordingThatFailsAfterHoursIsKept() {
        assertTrue(shouldQueueRecording(false, 3 * MeetingEnd.HOUR_MS, 100))
        assertTrue(shouldQueueRecording(false, 5_000, 100))
    }

    @Test
    fun aRecordingThatFailsAtOnceIsDiscarded() {
        assertFalse(shouldQueueRecording(false, 0, 100))
        assertFalse(shouldQueueRecording(false, 4_999, 100))
    }

    @Test
    fun anEmptyFileIsDiscarded() {
        assertFalse(shouldQueueRecording(true, 3 * MeetingEnd.HOUR_MS, 0))
        assertFalse(shouldQueueRecording(false, 3 * MeetingEnd.HOUR_MS, 0))
    }
}
