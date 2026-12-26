# Describe for Android

The Android app is the Describe website in a full-screen window (a *Trusted Web
Activity*). Lessons, flashcards and offline study all come from the site's
service worker (`learn/static/learn/js/sw.js`), so the app and the website stay
the same and need no separate update when lessons change. The app opens in
Chrome when the phone has it, and in a built-in WebView when it doesn't.

## Get the APK

GitHub builds it (`.github/workflows/android.yml`) whenever something in
`android/` changes, or when you press **Run workflow** on the *Android app*
workflow in the Actions tab.

- Every run: the APK is under **Artifacts** on the run's page (`describe-learn-apk`).
- On `master`, once signing is set up: it is also on the `android-latest`
  release, at one fixed link you can share with students:
  `https://github.com/describedatateam/Learning-Back-end-with-AI-Agent/releases/download/android-latest/describe-learn.apk`

To install, open the link on the phone, download the file, and allow
"Install unknown apps" for the browser when Android asks. Google Play is not
needed. Publishing there later is a one-time $25 developer fee.

## Signing (once)

Android only installs an update if it is signed with the same key as the app
already on the phone, and the site only opens without an address bar for an
app signed with the key named in `/.well-known/assetlinks.json`.

1. On GitHub, open the repository's **Settings → Secrets and variables → Actions**.
2. Press **New repository secret** twice and add:
   - `ANDROID_KEYSTORE_PASSWORD`: the password
   - `ANDROID_KEYSTORE_BASE64`: the keystore file, base64-encoded (one long line)
3. Run the *Android app* workflow again. The run summary says "Signed with the **release** key" when the secrets work.

Keep the keystore file and its password somewhere private and backed up. Never
commit them: this repository is public.

The key's SHA-256 fingerprint is in `ANDROID_CERT_SHA256` in
`config/settings.py` (or the `.env` variable of the same name). If you sign with
another key, or let Google Play re-sign the app, put that fingerprint there too,
separated by a comma.

## Another address

The app opens `describeHost` from `gradle.properties`
(`wafaalhayek.pythonanywhere.com`). If Describe moves, change it there and
rebuild. The new site must serve `/.well-known/assetlinks.json`, which Django
already does.

## Build on your own computer

With Android Studio, open this `android/` folder and use **Build → Build APK**.
From a terminal: `./gradlew assembleRelease` (set `KEYSTORE_PASSWORD` and put the
keystore at `android/describe.keystore` to sign it with the real key).
