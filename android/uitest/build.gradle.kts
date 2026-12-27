// Robolectric UI tests for the Android app. Run with tools/android_ui_tests.sh, which links resources first.
plugins { java }
repositories { mavenCentral(); google() }

val sdk = providers.environmentVariable("ANDROID_SDK").orElse(System.getProperty("user.home") + "/Android/Sdk").get()
val androidJar = files("$sdk/platforms/android-35/android.jar")
val linked = layout.buildDirectory.dir("linked")

java { toolchain { languageVersion.set(JavaLanguageVersion.of(17)) } }
sourceSets {
    main { java.srcDirs("../src", linked.map { it.dir("java") }) }
    test {
        java.srcDir("../../tests/android")
        java.include("dev/syncslop/reporter/**", "HomeStartupTest.java")
        resources.srcDir(linked.map { it.dir("resources") })
    }
}
dependencies {
    compileOnly(androidJar)
    testCompileOnly(androidJar)
    testRuntimeOnly(androidJar)
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.18.1")
    // androidx.test:monitor ships as an AAR; the script extracts its classes.jar here.
    testImplementation(files(linked.map { it.file("androidx-test-monitor-1.8.0.jar") }))
}
tasks.withType<JavaCompile> { options.encoding = "UTF-8" }
tasks.test {
    maxHeapSize = "1500m"
    systemProperty("robolectric.graphicsMode", "NATIVE")
    systemProperty("render.dir", layout.buildDirectory.dir("renders").get().asFile.path)
    testLogging { events("passed", "failed", "skipped"); exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
}
