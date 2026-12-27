# Describe for Android

The Android app is a [Capacitor](https://capacitorjs.com) app: a native Android
shell that opens the Describe site (`server.url` in `mobile/capacitor.config.json`)
and adds what a browser tab can't:

- a navy launch screen and status bar, and the Android back button goes back a page
  (on the first page it closes the app);
- files the site sends for download (slide PDFs) go to the phone's **Downloads**
  folder, and files the page builds itself (the Lab's `.zip`) open Android's share
  sheet, so they can be saved or sent (`MainActivity.java` and
  `learn/static/learn/js/native.js`);
- Describe links tapped in other apps open in the app;
- a short vibration when an exercise passes or a flashcard is right;
- a "You're offline" screen (`mobile/www/offline.html`) when the very first start
  has no internet. After that, the site's service worker keeps saved lessons and the
  language packs (see the site's **Downloads** page) on the phone.

Lessons and features still come from the site, so the app needs no update when the
site changes. Rebuild the app only when something in `android/` or `mobile/` changes.

It needs Android 8.0 or newer. Older phones can use the website in Chrome.

## Folders

- `mobile/`: Capacitor's settings (`capacitor.config.json`), its plugins
  (`package.json`) and the offline screen (`www/`).
- `android/`: the Android project. `npx cap sync android` (run in `mobile/`)
  writes the plugin list into it; the GitHub workflow does this before each build.

## Get the APK

GitHub builds it (`.github/workflows/android.yml`) whenever something in
`android/` or `mobile/` changes, or when you press **Run workflow** on the
*Android app* workflow in the Actions tab.

- Every run: the APK is under **Artifacts** on the run's page (`describe-learn-apk`).
- On `master`, once signing is set up: it is also on the `android-latest`
  release, at one fixed link you can share with students:
  `https://github.com/describedatateam/Learning-Back-end-with-AI-Agent/releases/download/android-latest/describe-learn.apk`

To install, open the link on the phone, download the file, and allow
"Install unknown apps" for the browser when Android asks. Phones with the
earlier app get this one as an update (same package name and signing key).
Google Play is not needed. Publishing there later is a one-time $25 developer fee.

## Signing (once)

Android only installs an update if it is signed with the same key as the app
already on the phone.

1. On GitHub, open the repository's **Settings → Secrets and variables → Actions**.
2. Press **New repository secret** twice and add:
   - `ANDROID_KEYSTORE_PASSWORD`: the password
   - `ANDROID_KEYSTORE_BASE64`: the keystore file, base64-encoded (one long line)
3. Run the *Android app* workflow again. The run summary says "Signed with the **release** key" when the secrets work.

Keep the keystore file and its password somewhere private and backed up. Never
commit them: this repository is public.

## Another address

The app opens the address in `mobile/capacitor.config.json` (`server.url`,
`server.allowNavigation`), `mobile/www/offline.html` (`SITE`) and the link filter in
`android/app/src/main/AndroidManifest.xml`. If Describe moves, change all three and
rebuild.

## Build on your own computer

Needs Node.js 24 or newer, JDK 21 and the Android SDK (Android Studio has both).

    cd mobile
    npm ci
    npx cap sync android
    cd ../android
    ./gradlew assembleRelease

Set `KEYSTORE_PASSWORD` and put the keystore at `android/describe.keystore` to sign
it with the real key. Or open `android/` in Android Studio after `npx cap sync`.
