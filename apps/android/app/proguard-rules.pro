# ML Kit (the Play services code scanner) finds its components by reflection: R8 stripped their constructors and
# "Scan the code" crashed the release build (2026-12-17, v1.0.34, NoSuchMethodException on CommonComponentRegistrar).
-keep class com.google.mlkit.** { *; }
-keep class com.google.android.gms.internal.mlkit_** { *; }
-keep class * implements com.google.firebase.components.ComponentRegistrar { <init>(); }
-keepclassmembers class * implements com.google.firebase.components.ComponentRegistrar { <init>(); }
