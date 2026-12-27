#!/usr/bin/env bash
# Robolectric UI tests and simulated renders for the Android app (no device or emulator).
# Renders land in android/uitest/build/renders. They are software renders: Android 12+ phones
# blur the dock on the GPU instead, so check the look on a phone too.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
sdk=${ANDROID_SDK:-$HOME/Android/Sdk}
tools=$sdk/build-tools/35.0.0
jdk=${JAVA_HOME_17:-/usr/lib/jvm/java-17-openjdk}
linked=$root/android/uitest/build/linked
cache=${XDG_CACHE_HOME:-$HOME/.cache}/syncslop-android-tests
monitor_sha=56cb7496a06d9f2dca7d3ff76c50a8a30bd18e00a24a3b267d5a31437b278e67

rm -rf "$linked"
mkdir -p "$linked/java" "$linked/resources/com/android/tools" "$linked/assets" "$cache"
# The worker assets the APK carries, so the bundled install path runs against real bytes.
cp "$root/worker/device_manager.py" "$linked/assets/device_manager.py"
cp "$root/worker/release_key.json" "$linked/assets/release_key.json"
if [ -f "$root/worker/release/syncslop-agent.zip" ]; then
    cp "$root/worker/release/syncslop-agent.zip" "$linked/assets/worker_agent.zip"
    cp "$root/worker/release/syncslop-agent.json" "$linked/assets/worker_agent.json"
fi
"$tools/aapt2" compile --dir "$root/android/res" -o "$linked/res.zip"
"$tools/aapt2" link --java "$linked/java" -o "$linked/resources.apk" -I "$sdk/platforms/android-35/android.jar" \
    --manifest "$root/android/AndroidManifest.xml" -A "$linked/assets" "$linked/res.zip"
cat > "$linked/resources/com/android/tools/test_config.properties" <<PROPS
android_resource_apk=$linked/resources.apk
android_merged_manifest=$root/android/AndroidManifest.xml
android_merged_assets=$linked/assets
android_custom_package=dev.syncslop.reporter
PROPS

aar=$cache/monitor-1.8.0.aar
if [ ! -f "$aar" ] || ! echo "$monitor_sha  $aar" | sha256sum -c --quiet; then
    curl -fsSL -o "$aar.part" https://dl.google.com/dl/android/maven2/androidx/test/monitor/1.8.0/monitor-1.8.0.aar
    echo "$monitor_sha  $aar.part" | sha256sum -c --quiet
    mv "$aar.part" "$aar"
fi
unzip -p "$aar" classes.jar > "$linked/androidx-test-monitor-1.8.0.jar"

cd "$root/android/uitest"
env -u JAVA_TOOL_OPTIONS JAVA_HOME="$jdk" ANDROID_SDK="$sdk" gradle test --no-daemon -q \
    -Dorg.gradle.java.installations.paths="$jdk" -Dorg.gradle.jvmargs=-Xmx768m "$@"
echo "Renders: $root/android/uitest/build/renders"
