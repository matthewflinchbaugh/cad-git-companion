import java.util.Properties

plugins { id("com.android.application"); id("org.jetbrains.kotlin.plugin.compose") }

val brandDir = file(providers.gradleProperty("brandDir").getOrElse(rootDir.resolve("brand").path))
val brand = Properties().apply { brandDir.resolve("brand.properties").reader().use { load(it) } }
fun brand(k: String) = brand.getProperty(k, "").trim()
val appVersion = providers.gradleProperty("versionName").getOrElse("0.0.1")
val appCode = appVersion.substringBefore('-').split('.').map { it.toIntOrNull() ?: 0 }
    .let { it.getOrElse(0) { 0 } * 1_000_000 + it.getOrElse(1) { 0 } * 1000 + it.getOrElse(2) { 0 } }.coerceAtLeast(1)
// keystore.properties: storeFile, storePassword, keyAlias, keyPassword. Never in git.
val keys = Properties().apply { rootProject.file("keystore.properties").let { if (it.exists()) it.reader().use { r -> load(r) } } }

// Each brand builds in its own folder, so two can be built one after the other without mixing.
layout.buildDirectory.set(rootDir.resolve("build/${brand("applicationId")}"))

android {
    namespace = "cadgit.app"
    compileSdk = 37
    defaultConfig {
        applicationId = brand("applicationId")
        minSdk = 29
        targetSdk = 36
        versionCode = appCode
        versionName = appVersion
        resValue("string", "app_name", brand("appName"))
        resValue("color", "accent", brand("accent"))
        for (k in listOf("appName", "libraryName", "kind", "server", "approverTeam", "accent", "updateKind", "updateServer", "updateRepo"))
            buildConfigField("String", k.replace(Regex("([A-Z])"), "_$1").uppercase(), "\"${brand(k)}\"")
    }
    signingConfigs { if (keys.isNotEmpty()) create("release") {
        storeFile = file(keys.getProperty("storeFile")); storePassword = keys.getProperty("storePassword")
        keyAlias = keys.getProperty("keyAlias"); keyPassword = keys.getProperty("keyPassword")
    } }
    buildTypes {
        debug { applicationIdSuffix = ".debug"; versionNameSuffix = "-debug"; resValue("string", "app_name", brand("appName") + " (test)") }
        release { if (keys.isNotEmpty()) signingConfig = signingConfigs.getByName("release"); isMinifyEnabled = true; isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro") }
    }
    buildFeatures { compose = true; buildConfig = true; resValues = true }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
    packaging { resources.excludes += "/META-INF/{AL2.0,LGPL2.1}" }
    sourceSets.getByName("main") { brandDir.resolve("res").let { if (it.isDirectory) res.srcDir(it) } }
}
dependencies {
    implementation(project(":core"))
    implementation(platform("androidx.compose:compose-bom:2026.09.00"))
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.activity:activity-compose:1.13.0")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.11.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.11.0")
    implementation("androidx.core:core-ktx:1.19.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
}
