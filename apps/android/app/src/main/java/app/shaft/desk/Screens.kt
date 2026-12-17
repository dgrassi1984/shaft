package app.shaft.desk

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import kotlinx.coroutines.launch

object Palette {
    val bg = Color(0xFF0B0C0F)
    val panel = Color(0xFF16181D)
    val text = Color(0xFFE9EAEE)
    val dim = Color(0xFF8D92A0)
    val brand = Color(0xFFE8A33D)
    val red = Color(0xFFE5484D)
    val green = Color(0xFF46A758)
}

@Composable
fun DeskTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = darkColorScheme(background = Palette.bg, surface = Palette.panel,
        primary = Palette.brand, onPrimary = Color.Black, onBackground = Palette.text, onSurface = Palette.text)) {
        Box(Modifier.fillMaxSize().background(Palette.bg)) { content() }
    }
}

// -- pairing ------------------------------------------------------------------------------------------------------------
@Composable
fun PairScreen(model: DeskModel) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var link by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    var working by remember { mutableStateOf(false) }

    fun submit(text: String) {
        working = true; error = null
        scope.launch {
            error = model.pair(text)
            working = false
        }
    }

    Row(Modifier.fillMaxSize().padding(32.dp), horizontalArrangement = Arrangement.spacedBy(32.dp)) {
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("SHAFT Desk", fontSize = 28.sp, fontWeight = FontWeight.SemiBold, color = Palette.text)
            Text("A desk display and microphone for your SHAFT instances.", color = Palette.dim)
            Spacer(Modifier.height(8.dp))
            Text("1. Install Tailscale on this phone and sign in with the same account as your Mac.", color = Palette.text)
            Text("2. On the Mac, open SHAFT → Settings → Server → Use SHAFT from iPhone, iPad or Android, " +
                "and choose Set up. It shows a code.", color = Palette.text)
            Text("3. Scan that code here, or paste the link it shows.", color = Palette.text)
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Button(enabled = !working, modifier = Modifier.fillMaxWidth(), onClick = {
                // a scanner that cannot start (no Play services module yet, a broken build) is said, never a crash:
                // pasting the link stays the way in
                try {
                    val scanner = GmsBarcodeScanning.getClient(context,
                        GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build())
                    scanner.startScan()
                        .addOnSuccessListener { code -> code.rawValue?.let { link = it; submit(it) } }
                        .addOnFailureListener { error = "The scanner did not start (${it.message}): scan the code with " +
                            "the camera app, copy the link, then Paste here." }
                } catch (e: Exception) {
                    error = "The scanner did not start (${e.message}): scan the code with the camera app, copy the " +
                        "link, then Paste here."
                }
            }) { Text("Scan the code") }
            OutlinedTextField(value = link, onValueChange = { link = it }, label = { Text("Or paste the link") },
                singleLine = true, modifier = Modifier.fillMaxWidth())
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedButton(onClick = {
                    val clip = context.getSystemService(ClipboardManager::class.java).primaryClip
                    clip?.getItemAt(0)?.coerceToText(context)?.toString()?.let { link = it }
                }) { Text("Paste") }
                Button(enabled = !working && link.isNotBlank(), onClick = { submit(link) }) {
                    Text(if (working) "Pairing…" else "Pair")
                }
            }
            error?.let { Text(it, color = Palette.red) }
        }
    }
}

// -- setup: the settings only the operator can change on the phone -----------------------------------------------------
private const val TAILSCALE = "com.tailscale.ipn"

private data class Step(val title: String, val detail: String, val done: Boolean?, val action: String?,
                        val run: () -> Unit)

@Composable
fun SetupScreen(onDone: () -> Unit) {
    val context = LocalContext.current
    var tick by remember { mutableIntStateOf(0) }     // re-read every state when the app comes back
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { tick++ }
    val micLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { tick++ }
    val notifyLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { tick++ }

    fun open(intent: Intent) {
        try { context.startActivity(intent) } catch (_: ActivityNotFoundException) {
            context.startActivity(Intent(Settings.ACTION_SETTINGS))
        }
    }

    val refresh = tick   // read so the states below recompute on resume
    val power = context.getSystemService(PowerManager::class.java)
    val steps = listOf(
        Step("Tailscale installed", "The phone reaches your Mac only over your private Tailscale network.",
            installed(context, TAILSCALE), "Get Tailscale") {
            open(Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=$TAILSCALE")))
        },
        Step("Tailscale always on", "Settings → Network → VPN → Tailscale (⚙) → Always-on VPN. Without it Android may " +
            "stop the VPN overnight and the desk goes blank.", null, "Open VPN settings") {
            open(Intent(Settings.ACTION_VPN_SETTINGS))
        },
        Step("Tailscale battery: Unrestricted", "App info → Battery → Unrestricted, so Android does not put the VPN " +
            "to sleep.", null, "Open Tailscale app info") {
            open(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$TAILSCALE")))
        },
        Step("SHAFT Desk battery: Unrestricted", "So recording and uploads keep going with the screen off.",
            power.isIgnoringBatteryOptimizations(context.packageName), "Allow") {
            open(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${context.packageName}")))
        },
        Step("Microphone", "For push-to-talk and meeting recording. Android shows a green dot whenever it is in use.",
            granted(context, Manifest.permission.RECORD_AUDIO), "Allow") {
            micLauncher.launch(Manifest.permission.RECORD_AUDIO)
        },
        Step("Notifications", "Android shows a notification while a meeting records; without this it is hidden.",
            if (Build.VERSION.SDK_INT >= 33) granted(context, Manifest.permission.POST_NOTIFICATIONS) else true, "Allow") {
            if (Build.VERSION.SDK_INT >= 33) notifyLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        },
        Step("Keep it on the charger", "The screen stays on while SHAFT Desk is open. Optional: Settings → Security → " +
            "App pinning keeps it in front; on Motorola, Settings → Battery → Battery health → Optimized charging " +
            "protects a phone that is always plugged in.", null, "Open battery settings") {
            open(Intent(Intent.ACTION_POWER_USAGE_SUMMARY))
        },
    )

    Row(Modifier.fillMaxSize().padding(24.dp), horizontalArrangement = Arrangement.spacedBy(24.dp)) {
        Column(Modifier.width(220.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("Phone settings", fontSize = 24.sp, fontWeight = FontWeight.SemiBold, color = Palette.text)
            Text("These are on the phone itself: SHAFT cannot change them for you. Each button opens the right page.",
                color = Palette.dim)
            Button(onClick = onDone) { Text("Done") }
        }
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            steps.forEach { s ->
                Row(Modifier.fillMaxWidth().background(Palette.panel, MaterialTheme.shapes.medium).padding(12.dp),
                    verticalAlignment = Alignment.CenterVertically) {
                    Text(when (s.done) { true -> "✓"; false -> "○"; null -> "•" },
                        color = if (s.done == true) Palette.green else Palette.dim, fontSize = 20.sp,
                        modifier = Modifier.width(32.dp))
                    Column(Modifier.weight(1f)) {
                        Text(s.title, color = Palette.text, fontWeight = FontWeight.Medium)
                        Text(s.detail, color = Palette.dim, fontSize = 13.sp)
                    }
                    if (s.action != null && s.done != true) {
                        TextButton(onClick = s.run) { Text(s.action) }
                    }
                }
            }
        }
    }
}

private fun installed(context: Context, pkg: String) = try {
    context.packageManager.getPackageInfo(pkg, 0); true
} catch (_: PackageManager.NameNotFoundException) { false }

private fun granted(context: Context, permission: String) =
    context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

@Composable
fun Pill(text: String, color: Color, onClick: () -> Unit, enabled: Boolean = true) {
    // dark pills (an unpicked choice) take light text; bright ones, dark text
    val ink = if (color.luminance() < 0.3f) Palette.text else Color.Black
    Button(onClick = onClick, enabled = enabled,
        colors = ButtonDefaults.buttonColors(containerColor = color, contentColor = ink),
        contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 14.dp, vertical = 4.dp)) {
        Text(text, fontSize = 14.sp)
    }
}
