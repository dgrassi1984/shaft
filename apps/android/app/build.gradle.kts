import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

// The version comes from git, as the Apple apps' does: the newest tag names it, the commit count numbers the build.
fun git(vararg args: String): String = providers.exec {
    commandLine("git", *args)
    isIgnoreExitValue = true
}.standardOutput.asText.get().trim()

val gitTag = git("describe", "--tags", "--abbrev=0", "--match", "v*").removePrefix("v").ifEmpty { "0.0.0" }
val gitCount = git("rev-list", "--count", "HEAD").toIntOrNull() ?: 1

// Release signing: a properties file kept outside the repository (release.sh passes -Psigning=<path>; default
// ~/.config/shaft/android/signing.properties) names the keystore and its passwords.
val signing = Properties().apply {
    val path = (findProperty("signing") as String?)
        ?: "${System.getProperty("user.home")}/.config/shaft/android/signing.properties"
    val f = file(path)
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "app.shaft.desk"
    compileSdk {
        version = release(37) { minorApiLevel = 1 }
    }

    defaultConfig {
        applicationId = "app.shaft.desk"
        minSdk = 29
        targetSdk = 37
        versionCode = gitCount
        versionName = gitTag
        // Loopback http, for driving a build against the DevServer fixture: debug builds always, a release build only
        // when made with -Pfixture=true (never by release.sh).
        val fixture = findProperty("fixture") == "true"
        buildConfigField("boolean", "FIXTURE_HTTP", fixture.toString())
        manifestPlaceholders["cleartext"] = fixture.toString()
    }

    signingConfigs {
        if (signing.getProperty("storeFile") != null) {
            create("release") {
                storeFile = file(signing.getProperty("storeFile"))
                storePassword = signing.getProperty("storePassword")
                keyAlias = signing.getProperty("keyAlias")
                keyPassword = signing.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        debug {
            buildConfigField("boolean", "FIXTURE_HTTP", "true")
            manifestPlaceholders["cleartext"] = "true"
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("release")
        }
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2026.12.00")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.13.0")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.11.1")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.11.1")
    implementation("com.squareup.okhttp3:okhttp:5.5.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20261213")
}
