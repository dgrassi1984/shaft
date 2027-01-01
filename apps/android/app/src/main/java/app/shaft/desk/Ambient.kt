package app.shaft.desk

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.SubcomposeLayout
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlinx.coroutines.delay

private val CLOCK = DateTimeFormatter.ofPattern("HH:mm")
private val DATE = DateTimeFormatter.ofPattern("EEEE\nd MMMM", Locale.ITALIAN)

/** Idle this long, the screen dims; any touch brings it back. */
private const val DIM_AFTER_MS = 5 * 60_000L

@Composable
fun AmbientScreen(model: DeskModel, onSetup: () -> Unit, onBrightness: (Float?) -> Unit) {
    val instances by model.instances.collectAsState()
    val waiting by model.waiting.collectAsState()
    val upcoming by model.upcoming.collectAsState()
    val offline by model.offline.collectAsState()
    val target by model.target.collectAsState()
    val talk by model.talk.collectAsState()
    val busy by model.busy.collectAsState()
    val recording by MeetingService.state.collectAsState()
    val pending by Uploads.pending.collectAsState()
    val uploadError by Uploads.error.collectAsState()
    val update by model.update.collectAsState()

    var now by remember { mutableStateOf(ZonedDateTime.now()) }
    var lastTouch by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var dimmed by remember { mutableStateOf(false) }
    var menu by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) {
        while (true) {
            now = ZonedDateTime.now()
            val idle = System.currentTimeMillis() - lastTouch > DIM_AFTER_MS
            val night = now.hour >= 21 || now.hour < 7
            // a meeting recording keeps the screen readable; a question waiting keeps it a little brighter
            val level = when {
                !idle || recording is MeetingService.Recording.On -> null
                night -> 0.01f
                waiting.isNotEmpty() -> 0.15f
                else -> 0.05f
            }
            dimmed = level != null
            onBrightness(level)
            delay(1_000)
        }
    }
    // slow drift, so a static layout does not mark an OLED panel
    val shift = ((now.minute / 3) % 4).let { listOf(0, 3, 6, 3)[it] }.dp

    Box(Modifier.fillMaxSize().pointerInput(Unit) {
        awaitPointerEventScope {
            while (true) { awaitPointerEvent(PointerEventPass.Initial); lastTouch = System.currentTimeMillis() }
        }
    }) {
        Row(Modifier.fillMaxSize().padding(start = 20.dp, end = 20.dp, top = 12.dp, bottom = 12.dp)
            .offset(x = shift, y = shift / 2), horizontalArrangement = Arrangement.spacedBy(20.dp)) {
            // -- left: time, meeting, push-to-talk
            Column(Modifier.weight(0.36f).fillMaxHeight(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                // the date beside the clock, not under it: the height goes to the day's meetings
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                    Text(now.format(CLOCK), fontSize = 64.sp, fontWeight = FontWeight.Light, color = Palette.text,
                        lineHeight = 64.sp, maxLines = 1)
                    Text(now.format(DATE).replaceFirstChar { it.uppercase() }, color = Palette.dim, maxLines = 2,
                        overflow = TextOverflow.Ellipsis)
                }
                Box(Modifier.weight(1f).fillMaxWidth()) {
                    MeetingCard(recording, upcoming, now.toInstant(), pending, uploadError)
                }
                TalkButton(model, target, talk)
            }
            // -- right: instances and what waits for him
            Column(Modifier.weight(0.64f).fillMaxHeight(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Row(Modifier.weight(1f).horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        instances.forEach { InstanceChip(it, it.name == target) { model.choose(it.name) } }
                    }
                    Text("⚙", fontSize = 22.sp, color = Palette.dim,
                        modifier = Modifier.clickable { menu = true }.padding(8.dp))
                }
                offline?.let { Text(it, color = Palette.red, fontSize = 13.sp, maxLines = 2) }
                update?.let { (version, url) ->
                    val context = LocalContext.current
                    Text("SHAFT Desk $version is available: tap to download and install it.", color = Palette.brand,
                        fontSize = 13.sp, modifier = Modifier.clickable {
                            context.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW,
                                android.net.Uri.parse(url)))
                        })
                }
                instances.firstOrNull { it.name == target }?.let { InstanceDetail(it) }
                if (talk != Talk.Idle && talk != Talk.Listening) TalkPanel(talk, onClose = model::dismissTalk)
                if (waiting.isEmpty()) {
                    Text("Nothing is waiting for you.", color = Palette.dim, modifier = Modifier.padding(top = 8.dp))
                } else {
                    LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(waiting, key = { it.kind + it.id }) { w -> WaitingCard(w, w.id in busy, model) }
                    }
                }
            }
        }
        if (dimmed) Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = 0.35f)))
    }

    if (menu) DeskMenu(model, onDismiss = { menu = false }, onSetup = { menu = false; onSetup() })
}

@Composable
private fun MeetingCard(recording: MeetingService.Recording, upcoming: UpcomingListing, now: Instant,
                        pending: Int, uploadError: String?) {
    val context = LocalContext.current
    val mic = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        if (ok) MeetingService.start(context)
    }
    val question by MeetingService.question.collectAsState()
    val scroll = if (recording is MeetingService.Recording.On) {
        Modifier.verticalScroll(rememberScrollState())
    } else Modifier
    Column(Modifier.fillMaxWidth().background(Palette.panel, RoundedCornerShape(12.dp)).then(scroll)
        .padding(if (question != null) 8.dp else 12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)) {
        when (recording) {
            is MeetingService.Recording.On -> {
                var elapsed by remember { mutableLongStateOf(0L) }
                LaunchedEffect(recording) {
                    while (true) { elapsed = (System.currentTimeMillis() - recording.sinceMs) / 1000; delay(1000) }
                }
                val asked = question
                if (asked == null) {
                    Text("● Recording  %d:%02d:%02d".format(elapsed / 3600, elapsed / 60 % 60, elapsed % 60),
                        color = Palette.red, fontWeight = FontWeight.SemiBold, fontSize = 18.sp)
                    Pill("Stop and send to the Mac", Palette.red, { MeetingService.stop(context) })
                } else {
                    Text(asked.headline(context), color = Palette.text, fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
                    Text(asked.detail, color = Palette.dim, fontSize = 12.sp, lineHeight = 15.sp)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Pill(asked.keepTitle, Palette.brand, { MeetingService.keep(context) })
                        Pill("Stop", Palette.red, { MeetingService.stop(context) })
                    }
                }
            }
            else -> {
                // Weight lets the pill and status lines take their measured height first.
                MeetingRows(remainingMeetings(upcoming.events, now), upcoming.today, now,
                    Modifier.weight(1f, fill = false))
                Pill("Record a meeting here", Palette.brand, {
                    if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                        MeetingService.start(context)
                    } else mic.launch(Manifest.permission.RECORD_AUDIO)
                })
                if (recording == MeetingService.Recording.StoppedAtLimit) {
                    Text("Recording stopped and saved: it reached the longest recording allowed.",
                        color = Palette.dim, fontSize = 12.sp)
                }
                (recording as? MeetingService.Recording.Failed)?.let { Text(it.message, color = Palette.red, fontSize = 12.sp) }
            }
        }
        if (pending > 0) Text("$pending recording${if (pending > 1) "s" else ""} uploading to the Mac",
            color = Palette.dim, fontSize = 12.sp)
        uploadError?.let { Text(it, color = Palette.red, fontSize = 12.sp, maxLines = 2) }
    }
}

@Composable
private fun MeetingRows(events: List<Upcoming>, today: Boolean, now: Instant, modifier: Modifier) {
    SubcomposeLayout(modifier.fillMaxWidth()) { constraints ->
        // Measure without a height limit so even a scaled-up text row is either whole or omitted.
        val rowConstraints = constraints.copy(minHeight = 0, maxHeight = Constraints.Infinity)
        val rows = subcompose("rows") {
            if (events.isEmpty()) {
                Text(if (today) "No more meetings today" else "No meeting in the next 30 minutes",
                    color = Palette.dim, fontSize = 13.sp)
            } else {
                events.forEach { event ->
                    val start = event.startInstant!!
                    Text(buildAnnotatedString {
                        withStyle(SpanStyle(color = if (start <= now) Palette.brand else Palette.text)) {
                            append(start.atZone(ZoneId.systemDefault()).format(CLOCK))
                        }
                        append("  ${event.title}")
                    }, color = Palette.text, fontSize = 15.sp, lineHeight = 20.sp, maxLines = 1,
                        overflow = TextOverflow.Ellipsis)
                }
            }
        }.map { it.measure(rowConstraints) }
        val visible = if (rows.sumOf { it.height } <= constraints.maxHeight) {
            rows
        } else if (events.isEmpty()) {
            emptyList()
        } else {
            val more = subcompose("more") {
                MoreMeetings(events.size)
            }.single().measure(rowConstraints)
            val fit = fitMeetingRows(rows.map { it.height }, more.height, constraints.maxHeight)
            val shown = rows.take(fit.visible)
            if (!fit.showMore) shown else if (fit.visible == 0) listOf(more) else {
                val remaining = subcompose("remaining") {
                    MoreMeetings(events.size - fit.visible)
                }.single().measure(rowConstraints)
                shown + remaining
            }
        }
        layout(constraints.maxWidth, visible.sumOf { it.height }) {
            var y = 0
            visible.forEach { row -> row.placeRelative(0, y); y += row.height }
        }
    }
}

@Composable
private fun MoreMeetings(count: Int) {
    Text("+$count more", color = Palette.dim, fontSize = 13.sp, lineHeight = 20.sp, maxLines = 1)
}

@Composable
private fun TalkButton(model: DeskModel, target: String?, talk: Talk) {
    val context = LocalContext.current
    val mic = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    val listening = talk == Talk.Listening
    DisposableEffect(model) {
        onDispose { model.cancelTalk() }
    }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
        Box(Modifier.size(84.dp).clip(CircleShape)
            .background(if (listening) Palette.red else Palette.brand)
            .clickable {
                when {
                    model.talk.value == Talk.Listening -> model.releaseTalk()
                    context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED ->
                        model.pressTalk()
                    else -> mic.launch(Manifest.permission.RECORD_AUDIO)
                }
            }, contentAlignment = Alignment.Center) {
            Text(if (listening) "●" else "🎙", fontSize = 30.sp, color = Color.Black)
        }
        Column(Modifier.weight(1f, fill = false)) {
            Text(if (listening) "Listening… tap to send" else "Tap to talk", color = Palette.text, fontWeight = FontWeight.Medium)
            Text(target?.let { "to $it" } ?: "No instance", color = Palette.dim, fontSize = 13.sp)
        }
        if (listening) TextButton(onClick = model::cancelTalk) { Text("Cancel", color = Palette.dim) }
    }
}

@Composable
private fun TalkPanel(talk: Talk, onClose: () -> Unit) {
    Column(Modifier.fillMaxWidth().heightIn(max = 140.dp).background(Palette.panel, RoundedCornerShape(12.dp))
        .clickable(onClick = onClose).padding(12.dp).verticalScroll(rememberScrollState())) {
        when (talk) {
            Talk.Idle, Talk.Listening -> {}
            is Talk.Working -> {
                talk.heard?.let { Text("You: $it", color = Palette.dim, fontSize = 13.sp) }
                Text(talk.what, color = Palette.text)
            }
            is Talk.Reply -> {
                Text("You: ${talk.heard}", color = Palette.dim, fontSize = 13.sp)
                Text(talk.text, color = Palette.text)
                talk.incomplete?.let { Text(it, color = Palette.red, fontSize = 13.sp) }
            }
            is Talk.Failed -> Text(talk.message, color = Palette.red)
        }
    }
}

@Composable
private fun InstanceChip(i: Instance, selected: Boolean, onClick: () -> Unit) {
    val active = i.replying || i.state == "in a cycle" || i.state == "in conversation"
    Row(Modifier.clip(RoundedCornerShape(20.dp))
        .background(if (selected) Palette.panel else Color.Transparent)
        .border(1.dp, if (selected) Palette.brand else Palette.panel, RoundedCornerShape(20.dp))
        .clickable(onClick = onClick).padding(horizontal = 12.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(if (active) Palette.green else Palette.dim))
        Text(i.name, color = Palette.text, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal)
        if (i.unread) Box(Modifier.size(6.dp).clip(CircleShape).background(Palette.brand))
    }
}

@Composable
private fun InstanceDetail(i: Instance) {
    Column(Modifier.fillMaxWidth()) {
        Text("${i.state}${if (i.since.isNotBlank()) " · ${i.since}" else ""}", color = Palette.dim, fontSize = 13.sp)
        val line = i.now?.let { "Now: $it" } ?: i.next?.let { "Next: $it" } ?: i.line
        if (line.isNotBlank()) Text(line, color = Palette.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun WaitingCard(w: Waiting, busy: Boolean, model: DeskModel) {
    var picked by remember(w.id) { mutableStateOf(setOf<Int>()) }
    Column(Modifier.fillMaxWidth().background(Palette.panel, RoundedCornerShape(12.dp)).padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)) {
        val who = w.instance?.let { "$it · " } ?: ""
        val kind = when (w.kind) { "approval" -> "approval"; "question" -> "question"; "reminder" -> "reminder"
            else -> "message" }
        Text(who + kind, color = Palette.brand, fontSize = 12.sp)
        // What can be answered here shows whole.
        Text(w.text ?: w.title, color = Palette.text, overflow = TextOverflow.Ellipsis,
            maxLines = if (w.kind == "approval" || w.choices.isNotEmpty()) Int.MAX_VALUE else 6)
        w.choices.forEach { c -> c.detail?.let { Text("${c.label}: $it", color = Palette.dim, fontSize = 13.sp) } }
        w.detail?.let { Text(it, color = Palette.dim, fontSize = 13.sp) }
        when {
            // `text` holds everything that would change. Without it (an older server) only the title is known.
            w.kind == "approval" && w.text == null -> Text("Review it on the Mac or iPhone.", color = Palette.dim,
                fontSize = 12.sp)
            w.kind == "approval" -> Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill("Approve", Palette.green, { model.approval(w, "approve") }, enabled = !busy)
                Pill("Decline", Palette.dim, { model.approval(w, "decline") }, enabled = !busy)
            }
            w.kind == "question" && w.choices.isNotEmpty() && w.file != null && w.instance != null -> {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    w.choices.forEachIndexed { i, c ->
                        val on = i in picked
                        Pill(c.label, if (on) Palette.brand else Color(0xFF2A2D35), {
                            picked = if (w.multiple) (if (on) picked - i else picked + i) else setOf(i)
                        }, enabled = !busy)
                    }
                }
                if (picked.isNotEmpty()) Pill(if (busy) "Sending…" else "Send answer", Palette.green,
                    { model.answer(w, picked.sorted()) }, enabled = !busy)
            }
            w.kind == "question" -> Text("Answer with push-to-talk, or on the Mac or iPhone.", color = Palette.dim,
                fontSize = 12.sp)
        }
    }
}

@Composable
private fun DeskMenu(model: DeskModel, onDismiss: () -> Unit, onSetup: () -> Unit) {
    var language by remember { mutableStateOf(model.store.language) }
    var longestHours by remember { mutableStateOf(model.store.longestHours) }
    var askOnSilence by remember { mutableStateOf(model.store.askOnSilence) }
    var confirmUnpair by remember { mutableStateOf(false) }
    AlertDialog(onDismissRequest = onDismiss, confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
        title = { Text("SHAFT Desk ${BuildConfig.VERSION_NAME}") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("Push-to-talk language", color = Palette.dim)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf("it" to "Italiano", "en" to "English").forEach { (code, label) ->
                        Pill(label, if (language == code) Palette.brand else Color(0xFF2A2D35), {
                            language = code; model.store.language = code
                        })
                    }
                }
                Text("Longest recording", color = Palette.dim)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    MeetingEnd.longestChoices.forEach { hours ->
                        Pill(MeetingEnd.longestTitle(hours), if (longestHours == hours) Palette.brand else Color(0xFF2A2D35), {
                            longestHours = hours; model.store.longestHours = hours
                        })
                    }
                }
                Text("Ask when nobody speaks", color = Palette.dim)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf(true to "On", false to "Off").forEach { (enabled, label) ->
                        Pill(label, if (askOnSilence == enabled) Palette.brand else Color(0xFF2A2D35), {
                            askOnSilence = enabled; model.store.askOnSilence = enabled
                        })
                    }
                }
                TextButton(onClick = onSetup) { Text("Phone settings…") }
                if (!confirmUnpair) TextButton(onClick = { confirmUnpair = true }) { Text("Unpair this phone", color = Palette.red) }
                else Pill("Unpair now: pairing again needs a new code", Palette.red, { model.unpair(); onDismiss() })
            }
        })
}
