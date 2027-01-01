# CAD Git Companion for Android

Browse projects, download single files, open them in SolidCraft, and save new versions with the same rules as the desktop app
(`companion/cadgit`): STEP is the shared copy, outdated saves are refused, locks are respected, protected projects go for approval.

- `core/`: rules and the Gitea/Forgejo, GitHub and GitLab connectors. No Android code. Talks to the server's web API and Git LFS; no git clone.
- `app/`: the screens, and the "CAD Library" that appears in other apps' Open and Save screens (`CadProvider`).
- `brand/`: name, colours, default server and update source. Point `-PbrandDir` at another folder to make your own edition.

**Build:** `packaging/build-android.sh VERSION [BRAND_DIR [OUT_DIR]]`. Needs the Android SDK and a git-ignored `android/keystore.properties`.

**Versions:** use the same number as the release it is attached to. The update check compares the app's version with the release tag.

**Saving from SolidCraft:** SolidCraft works on its own copy, so export as STEP, choose *CAD Library*, and tap the file. This app then asks what changed.

**Tests:** `./gradlew :core:test`. Set `CADGIT_LIVE` to a file describing a throwaway Gitea (see `LiveTest`) to run the save rules for real.

Not supported: STEP previews, and plain git servers without a web API. The GitHub and GitLab connectors haven't been tested against live servers yet.
