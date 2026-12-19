plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

val hasGoogleServices = file("google-services.json").exists()
if (hasGoogleServices) {
    apply(plugin = "com.google.gms.google-services")
}

android {
    namespace = "com.wacrm.mobile"
    compileSdk = flutter.compileSdkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = "com.wacrm.mobile"
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        manifestPlaceholders["remoteCallFirebaseEnabled"] = hasGoogleServices.toString()
    }

    sourceSets {
        getByName("main") {
            if (hasGoogleServices) {
                kotlin.srcDir("src/firebase/kotlin")
            }
        }
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.getByName("debug")
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

dependencies {
    // Persistent background call-log synchronization. WorkManager stores the
    // unique periodic request across process death and reboots.
    implementation("androidx.work:work-runtime:2.10.1")

    // Remote Mobile SIM calling over Firebase Cloud Messaging. Only included
    // when the project supplies app/google-services.json.
    if (hasGoogleServices) {
        implementation(platform("com.google.firebase:firebase-bom:33.7.0"))
        implementation("com.google.firebase:firebase-messaging")
    }
}

flutter {
    source = "../.."
}
