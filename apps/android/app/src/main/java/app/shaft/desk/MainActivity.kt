package app.shaft.desk

import android.Manifest
import android.app.Application
import android.content.pm.PackageManager
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat

class DeskApp : Application()

class MainActivity : ComponentActivity() {
    private val model: DeskModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // A desk display: the screen stays on while the app is in front (it lives on the charger).
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        WindowInsetsControllerCompat(window, window.decorView).apply {
            hide(WindowInsetsCompat.Type.systemBars())
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
        WindowCompat.setDecorFitsSystemWindows(window, false)
        setContent {
            DeskTheme {
                val pairing by model.pairing.collectAsState()
                var showSetup by remember { mutableStateOf(!model.store.setupDone) }
                when {
                    pairing == null -> PairScreen(model)
                    showSetup -> SetupScreen(onDone = { model.store.setupDone = true; showSetup = false })
                    else -> {
                        LaunchedEffect(pairing) { model.startPolling() }
                        AmbientScreen(model, onSetup = { showSetup = true }, onBrightness = ::brightness)
                    }
                }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        if (model.pairing.value != null) model.startPolling()
        Uploads.kick(this)
    }

    override fun onStop() {
        super.onStop()
        if (model.talk.value == Talk.Listening) model.cancelTalk()
        model.stopPolling()
    }

    /** The ambient screen dims itself when nobody touches it (`level` 0..1, or null for the system's). */
    private fun brightness(level: Float?) {
        window.attributes = window.attributes.apply {
            screenBrightness = level ?: WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
        }
    }

    fun hasMic() = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
}
