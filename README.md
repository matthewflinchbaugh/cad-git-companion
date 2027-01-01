# CAD Git Companion

Keep CAD files in git and work on them as if they were on your own disk. A desktop app for Windows,
macOS and Linux, plus a plugin for [SolidCraft](https://github.com/tangency-labs/solidcraft).

- **Browse** your projects as picture cards, with a 3D preview of STEP, SolidCraft, STL and 3MF files
  and 2D previews of DXF, DWG and SVG drawings.
- **Download, save and sync.** Every time you save a CAD file, the app asks *what did you change?*, then
  commits and pushes it.
- **Lock files** while you edit them, so two people don't change the same part at once (Git LFS locks).
- **Forks:** make your own copy of a project, see everyone else's next to the original, and offer your
  changes back.
- **Approvals:** when the main branch is protected, saves go to your own branch as a change request.
  Approvers see before-and-after previews and approve the change to update main, or send it back with a note.
- **Remove from this computer:** delete your downloaded copy. The project stays on the server.
- **One file everyone edits:** STEP is the master copy. SolidCraft and Fusion files stay on your own computer
  (each repo has a `.gitignore` for them); originals you want to keep go read-only in `_reference/`.
  Locking a design locks it in every format, including its `_reference/` original.
- **Fusion 360 too:** "Open in Fusion 360" next to "Open in SolidCraft". The app installs a small Fusion add-in
  with a **Save to CAD Library** button (File menu) that exports the STEP straight back to the file it came from
  and shares it. SolidCraft's Save & Commit does the same, so nobody picks folders by hand.
- **Nobody undoes anyone else's work:** a save is refused when someone saved a newer version of the file after
  you got your copy. You choose to save yours as a copy beside theirs, or take the latest (yours is kept aside).
  CAD files are locked before saving, and a file someone else has locked can't be saved.
- **Approvals that can't roll work back:** changes that conflict, or were made from an older version, are flagged
  and can't be approved until they're redone. Approvers can approve their own changes where the server allows it
  (Gitea/Forgejo admins; GitHub admin bypass; GitLab approval rules), and break forgotten locks. Locks unused
  for 7 days are released (configurable).
- **Stays up to date:** the app checks this repo's GitHub releases, installs newer versions by itself and
  restarts (turn off in Settings). `--update` does the same from a script.
- **Big repos, one folder at a time:** for a repo with folders, pick the folders to download (with sizes,
  at any depth). The rest stays on the server. The Files tab is a searchable folder tree, and right-clicking
  a folder downloads it or removes it from this computer.
- **Linked files come along:** opening a file downloads its folder, then the files it links to, even from
  other repos in your library: SolidCraft linked parts and drawing sources, and multi-file STEP assemblies.
  Fusion (.f3d) links point at Autodesk's cloud and can't be followed.

CAD Git Companion is not made by or affiliated with the SolidCraft project. It works with SolidCraft
through SolidCraft's public plugin and control interfaces.

## Git platforms

Add an account under **Account** and pick its platform:

| | Gitea / Forgejo | GitHub | GitLab | Plain git server |
|---|---|---|---|---|
| Browse, download, save | ✓ | ✓ | ✓ | ✓ (you list the repo addresses) |
| Large files and file locks (Git LFS) | ✓ | ✓ | ✓ | ✓ if the server supports Git LFS |
| Previews without downloading | ✓ | ✓ | ✓ | after downloading |
| Download one folder at a time | ✓ | ✓ | ✓ | whole repo only |
| Create projects, forks, offer changes | ✓ | ✓ | ✓ (merge requests) | none |
| Approvals before main | ✓ | ✓ (reviews) | ✓ (some approval rules need a paid GitLab plan) | none |

Sign in with a **personal access token**. The account screen opens the right token page for each
platform and says which permissions the token needs. For a plain git server you can leave the token
empty to use your SSH keys or git credential helper.

**Who can approve.** The server's own rules decide this, through branch protection and required reviews.
The app shows **Approve** to people who can merge. On Gitea you can name an approver team, such as
*Approvers*, so that only that team sees approvals. You can turn off the approval workflow for an account
under **Account**.

## Install

Download the file for your system from the Releases page:

- **Windows:** unzip `CAD-Git-Companion-<ver>-windows.zip` and run `CAD Git Companion.exe`.
- **macOS (Apple silicon):** unzip `...-macos-arm64.zip` and move the app to Applications. The app
  isn't signed, so right-click it and choose **Open** the first time.
- **Linux (x86-64):** extract `...-linux-x86_64.tar.gz` and run `CAD Git Companion/CAD Git Companion`.
- **Android (10 or later):** open `...-android.apk` on the device and allow the install when asked. It works with
  Gitea/Forgejo, GitHub and GitLab, not plain git servers, and can't preview STEP files. To save from SolidCraft
  for Android, export as STEP and choose **CAD Library**. See [android/README.md](android/README.md).

On first run the desktop app checks for **Git**, **Git LFS** and **SolidCraft**, and offers to install
anything that's missing:

- Windows uses winget.
- macOS uses Homebrew.
- Linux uses apt, dnf, zypper or pacman.

**SolidCraft plugin:** in SolidCraft, go to Preferences › Plugins › Install plugin, choose
`cad-git-companion-<ver>.zip`, and give it your library folder (`~/CAD Library` by default). The plugin
adds a **Git** group and a **CAD Library** panel. It works through the companion app, so keep the app
running; it lives in the system tray.

## How projects are kept on disk

Downloaded projects go to `<library>/<server>/<owner>/<project>`. New projects get a `.gitattributes`
that stores these file types in Git LFS and makes them lockable:

- **CAD and mesh files:** `.sc`, `.step`/`.stp`, `.f3d`, `.stl`, `.3mf`, `.iges`
- **Drawings:** `.dxf`, `.dwg`

SVG stays as text but can be locked too.

## Build from source

```bash
cd companion && python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/cad-git-companion
```

```bash
packaging/build-app.sh        # macOS / Linux app into dist/
```

```bash
plugin/build.sh               # SolidCraft plugin -> plugin/dist/cad-git-companion-<ver>.zip
```

On Windows, run `packaging\build-app.ps1` in PowerShell.

`.gitea/workflows/release.yml` builds the Linux and Windows apps when a `v*` tag is pushed, and
attaches them to the release. It needs a Gitea or Forgejo Actions runner labelled `linux` (Docker) and
one labelled `windows` (host mode, with Python 3.12 and Git installed).

### Adding a git platform

Each platform has a connector in `companion/cadgit/forges/`. Subclass `Forge` from `base.py`,
return data in the shapes its docstrings describe, list the features the platform has, and register
it in `forges/__init__.py`.

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE).
