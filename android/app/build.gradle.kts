// The Describe Android app: a Trusted Web Activity that opens the Describe site full screen
// in Chrome (or a WebView on phones without Chrome). The site's service worker does the
// offline work, so the app and the website are the same thing. See android/README.md.
plugins {
    id("com.android.application")
}

val host = providers.gradleProperty("describeHost").get()
val keystore = rootProject.file("describe.keystore")  // written by the GitHub workflow from a secret

android {
    namespace = "app.describe.learn"
    compileSdk = 35

    defaultConfig {
        applicationId = "app.describe.learn"
        minSdk = 21
        targetSdk = 35
        versionCode = (System.getenv("GITHUB_RUN_NUMBER") ?: "1").toInt()
        versionName = "1.0.${System.getenv("GITHUB_RUN_NUMBER") ?: "0"}"
        manifestPlaceholders["hostName"] = host
        manifestPlaceholders["defaultUrl"] = "https://$host/?source=app"
        // Links this app to the site; the site answers with /.well-known/assetlinks.json.
        resValue(
            "string", "asset_statements",
            "[{\\\"relation\\\": [\\\"delegate_permission/common.handle_all_urls\\\"], " +
                "\\\"target\\\": {\\\"namespace\\\": \\\"web\\\", \\\"site\\\": \\\"https://$host\\\"}}]"
        )
    }

    signingConfigs {
        create("release") {
            if (keystore.exists()) {
                storeFile = keystore
                storePassword = System.getenv("KEYSTORE_PASSWORD")
                keyAlias = "describe"
                keyPassword = System.getenv("KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName(if (keystore.exists()) "release" else "debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("com.google.androidbrowserhelper:androidbrowserhelper:2.5.0")
}
