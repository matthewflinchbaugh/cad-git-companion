package cadgit.app

import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.core.content.FileProvider
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import cadgit.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File

enum class Screen { PROJECTS, APPROVALS, SETTINGS }

data class Ui(
    val account: Account? = null, val screen: Screen = Screen.PROJECTS, val repos: List<Repo> = emptyList(), val orgs: List<String> = emptyList(),
    val query: String = "", val group: String? = null, val onDevice: Set<String> = emptySet(), val unsaved: Map<String, List<String>> = emptyMap(),
    val repo: String? = null, val rows: List<Row> = emptyList(), val rowsFor: String? = null, val folder: String = "", val selected: String? = null,
    val history: List<Commit>? = null, val preview: File? = null, val approver: Boolean = false, val changes: List<ChangeRequest>? = null,
    val busy: String? = null, val error: String? = null, val message: String? = null, val offline: Boolean = false,
    val saving: List<String>? = null, val exported: String? = null, val blocked: SaveBlocked? = null, val update: Release? = null,
)

class Model : ViewModel() {
    private val app = App.instance
    val ui = MutableStateFlow(Ui(account = app.account()))
    private val lib get() = app.library ?: throw LibraryError("Sign in first.")
    private val one = Mutex()

    init {
        if (ui.value.account != null && app.library == null) ui.update { it.copy(account = null, error = "Please sign in again.") }
        if (app.library != null) { showCached(); ui.update { it.copy(repo = app.pref("repo")) }; refresh() }
        viewModelScope.launch { app.exported.collect { if (it != null) showExport(it) } }
        checkUpdate()
    }

    /** Run one job at a time off the main thread, showing what it's doing and any problem in plain words. */
    private fun job(what: String, quiet: Boolean = false, f: suspend () -> Unit) = viewModelScope.launch {
        one.withLock {
            ui.update { it.copy(busy = what) }
            try { withContext(Dispatchers.IO) { f() } }
            catch (e: SaveBlocked) { ui.update { it.copy(blocked = e) } }
            catch (e: kotlinx.coroutines.CancellationException) { throw e }
            catch (e: Exception) { if (!quiet) ui.update { it.copy(error = e.message ?: e.javaClass.simpleName) } }
            finally { ui.update { it.copy(busy = null) } }
        }
    }
    private fun say(s: String) = ui.update { it.copy(message = s) }
    fun clearError() = ui.update { it.copy(error = null) }
    fun clearMessage() = ui.update { it.copy(message = null) }

    private fun showCached() { val l = lib; ui.update { it.copy(repos = l.repos, orgs = l.orgs, onDevice = l.repos.filter { r -> l.hasLocal(r.fullName) }.map { r -> r.fullName }.toSet(), unsaved = l.allUnsaved()) } }

    // --- account ---
    fun signIn(kind: String, server: String, token: String) = job("Signing in…") {
        var s = server.trim().trimEnd('/')
        if (s.isNotEmpty() && "://" !in s) s = (if (Regex("^(\\d+\\.){3}\\d+(:\\d+)?$").matches(s) || '.' !in s) "http://" else "https://") + s
        if (s.isEmpty()) s = when (kind) { "github" -> "https://github.com"; "gitlab" -> "https://gitlab.com"; else -> throw LibraryError("Type your server's address.") }
        val t = token.trim(); if (t.isEmpty()) throw LibraryError("Paste your access token.")
        val login = Forge.make(kind, s, t).me()
        app.signIn(Account(kind, s, login), t)
        ui.update { Ui(account = app.account(), busy = "Loading projects…") }
        lib.refresh(); showCached()
    }
    fun signOut() { app.signOut(); ui.value = Ui() }

    // --- projects ---
    fun refresh() = job("Checking the server…") {
        try { lib.refresh(); ui.update { it.copy(offline = false) } } catch (e: ForgeError) {
            if (e.status != 0 || lib.repos.isEmpty()) throw e
            ui.update { it.copy(offline = true) }
        }
        showCached(); loadRows()
    }
    /** Back in front: another app may have changed files. */
    fun resumed() { if (app.library != null && ui.value.busy == null) job("Checking files…", quiet = true) { showCached(); loadRows() } }
    fun search(q: String) = ui.update { it.copy(query = q) }
    fun group(g: String?) = ui.update { it.copy(group = g) }
    fun go(s: Screen) { ui.update { it.copy(screen = s) }; if (s == Screen.APPROVALS) loadChanges() }

    fun open(full: String) {
        app.pref("repo", full)
        ui.update { it.copy(repo = full, rows = emptyList(), rowsFor = null, folder = "", selected = null, history = null, preview = null, approver = false) }
        job("Opening…") { loadRows(); if (!ui.value.offline) { val a = runCatching { lib.forge.canApprove(full) }.getOrDefault(false); ui.update { if (it.repo == full) it.copy(approver = a) else it } } }
    }
    fun back(): Boolean = ui.value.let { u -> when {
        u.screen != Screen.PROJECTS -> { ui.update { it.copy(screen = Screen.PROJECTS) }; true }
        u.selected != null -> { ui.update { it.copy(selected = null, history = null, preview = null) }; true }
        u.folder.isNotEmpty() -> { ui.update { it.copy(folder = Rules.folder(it.folder)) }; true }
        u.repo != null -> { app.pref("repo", null); ui.update { it.copy(repo = null, rows = emptyList(), rowsFor = null) }; true }
        else -> false
    } }
    private fun loadRows() {
        val full = ui.value.repo ?: return
        if (lib.repos.none { it.fullName == full }) { app.pref("repo", null); ui.update { it.copy(repo = null) }; return }
        val rows = try { lib.rows(full).also { ui.update { it.copy(offline = false) } } } catch (e: ForgeError) {
            if (e.status != 0) throw e
            ui.update { it.copy(offline = true) }
            val un = lib.unsaved(full).toSet(); val here = lib.localPaths(full).toSet()
            lib.knownPaths(full).filterNot { it.startsWith(".git") }.map { p -> Row(p, if (Rules.isReference(p)) State.REFERENCE else if (p !in here) State.REMOTE else if (p in un) State.CHANGED else if (Rules.isNative(p)) State.LOCAL else State.CURRENT, if (p in here) lib.file(full, p).length() else 0, null, null, false) }
        }
        ui.update { if (it.repo != full) it else it.copy(rows = rows, rowsFor = full, unsaved = it.unsaved + (full to rows.filter { r -> r.unsaved }.map { r -> r.path }), onDevice = if (rows.any { r -> r.onDevice }) it.onDevice + full else it.onDevice - full) }
    }
    fun folder(f: String) = ui.update { it.copy(folder = f, selected = null, history = null, preview = null) }
    fun select(path: String) {
        ui.update { it.copy(selected = path, history = null, preview = null) }
        val full = ui.value.repo ?: return
        job("Loading history…", quiet = true) {
            val r = lib.repo(full); val here = lib.file(full, path)
            if (Rules.ext(path) in PREVIEWS) ui.update { if (it.selected == path) it.copy(preview = here.takeIf { f -> f.exists() }) else it }
            val h = lib.forge.history(full, r.branch, path)
            ui.update { if (it.selected == path) it.copy(history = h) else it }
        }
    }

    // --- files ---
    fun download(paths: List<String>) { val full = ui.value.repo ?: return
        job("Downloading…") {
            try { lib.download(full, paths) { i, p -> ui.update { it.copy(busy = "Downloading ${Rules.name(p)}" + if (paths.size > 1) " (${i + 1} of ${paths.size})" else "") } } } finally { loadRows() }
            ui.value.selected?.takeIf { it in paths && Rules.ext(it) in PREVIEWS }?.let { p -> ui.update { it.copy(preview = lib.file(full, p)) } }
        } }
    fun removeLocal(paths: List<String>) { val full = ui.value.repo ?: return; job("Removing…") { lib.removeLocal(full, paths); ui.update { it.copy(preview = null) }; loadRows(); say("Removed from this device. The server still has it.") } }
    fun deleteOnServer(path: String, why: String) { val full = ui.value.repo ?: return
        job("Deleting…") { val r = lib.save(full, why, emptyList(), listOf(path)); ui.update { it.copy(selected = null) }; loadRows(); say(if (r == Saved.PROPOSED) "Sent for approval. It's deleted once an approver agrees." else "Deleted. Its history is kept.") } }
    fun lock(path: String) { val full = ui.value.repo ?: return; job("Locking…") { lib.lock(full, path); loadRows() } }
    fun unlock(path: String, force: Boolean) { val full = ui.value.repo ?: return; job("Unlocking…") { if (force) lib.breakLock(full, path) else lib.unlock(full, path); loadRows() } }
    fun addFiles(uris: List<Uri>) { val full = ui.value.repo ?: return
        job("Adding…") {
            val added = uris.map { u ->
                val name = app.contentResolver.query(u, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c -> if (c.moveToFirst()) c.getString(0) else null } ?: u.lastPathSegment ?: "file"
                val path = (if (ui.value.folder.isEmpty()) "" else ui.value.folder + "/") + name.replace('/', '-').trimStart('.')
                if (Rules.isReference(path)) throw LibraryError("The originals in _reference can't be changed.")
                if (path in lib.knownPaths(full)) { if (!lib.file(full, path).exists()) lib.download(full, listOf(path)); if (path in lib.unsaved(full)) throw LibraryError("$name already has unsaved changes on this device. Save those first.") }
                val f = lib.file(full, path); f.parentFile!!.mkdirs(); val tmp = File(f.path + Library.PART)
                (app.contentResolver.openInputStream(u) ?: throw LibraryError("Couldn't read $name.")).use { i -> tmp.outputStream().use { i.copyTo(it) } }
                if (!tmp.renameTo(f)) throw LibraryError("Couldn't add $name."); path
            }
            loadRows(); added.filterNot { Rules.isNative(it) }.takeIf { it.isNotEmpty() }?.let { p -> ui.update { it.copy(saving = p) } }
        } }

    /** Newest version, locked for me, then into SolidCraft (or the app the person picks). */
    fun openIn(ctx: Context, path: String, solidcraft: Boolean) { val full = ui.value.repo ?: return
        job("Opening ${Rules.name(path)}…") {
            val row = ui.value.rows.firstOrNull { it.path == path }; var note: String? = null
            if (row?.state == State.REMOTE || row?.state == State.OUTDATED || !lib.file(full, path).exists()) lib.download(full, listOf(path))
            if (solidcraft && !ui.value.offline && !Rules.isReference(path) && Rules.isLockable(path) && row?.state != State.NEW) {
                if (row?.lock != null && row.lock!!.owner != ui.value.account?.login) note = "${row.lock!!.owner} has this locked, so you can look but not save."
                else try { lib.lock(full, path, auto = true) } catch (e: Exception) { note = "Opened without a lock: ${e.message}" }
            }
            if (row?.state == State.CONFLICT) note = "You have changes here, but a newer version exists on the server."
            if (!Rules.isReference(path)) app.pref("opened", "$full|$path")
            val uri = FileProvider.getUriForFile(app, "${app.packageName}.files", lib.file(full, path))
            val i = Intent(Intent.ACTION_VIEW).setDataAndType(uri, CadProvider.mime(path)).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK).also { it.clipData = ClipData.newRawUri(null, uri) }
            if (solidcraft) i.setPackage(SOLIDCRAFT)
            withContext(Dispatchers.Main) {
                try { ctx.startActivity(if (solidcraft) i else Intent.createChooser(i, "Open ${Rules.name(path)} with").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                catch (e: android.content.ActivityNotFoundException) { throw LibraryError(if (solidcraft) "SolidCraft isn't installed on this device." else "No app here opens this kind of file.") }
            }
            loadRows(); note?.let { say(it) }
        } }

    // --- saving ---
    private fun showExport(ref: FileRef) {
        if (app.library?.repos?.none { it.fullName == ref.repo } != false) { app.exportHandled(); return }
        ui.update { it.copy(screen = Screen.PROJECTS, repo = ref.repo, folder = Rules.folder(ref.path), selected = null) }; app.pref("repo", ref.repo)
        job("Looking at ${Rules.name(ref.path)}…") { loadRows(); ui.update { it.copy(exported = ref.path, saving = listOf(ref.path)) } }
    }
    fun askSave() = ui.update { u -> u.copy(saving = u.rows.filter { it.unsaved }.map { it.path }) }
    fun cancelSave() { ui.update { it.copy(saving = null, exported = null) }; app.exportHandled() }
    /** Files of the same type this export could be the next version of: the one opened last comes first. */
    fun replaceable(path: String): List<String> {
        val u = ui.value; if (u.rows.firstOrNull { it.path == path }?.state != State.NEW) return emptyList()
        val opened = app.pref("opened")?.split('|', limit = 2)?.takeIf { it[0] == u.repo }?.get(1)
        return u.rows.filter { it.path != path && it.sha != null && !Rules.isReference(it.path) && !it.unsaved && Rules.ext(it.path) == Rules.ext(path) }.map { it.path }
            .sortedWith(compareBy({ it != opened }, { Rules.folder(it) != Rules.folder(path) }, { it.lowercase() }))
    }
    fun save(text: String, paths: List<String>, replace: Pair<String, String>? = null) { val full = ui.value.repo ?: return
        ui.update { it.copy(saving = null, exported = null) }; app.exportHandled()
        job("Saving…") {
            var p = paths
            if (replace != null) { lib.replaceWith(full, replace.first, replace.second); p = (p - replace.first + replace.second).distinct() }
            try { when (lib.save(full, text, p)) {
                Saved.PUSHED -> say("Saved. Everyone now gets this version."); Saved.PROPOSED -> say("Sent for approval. It becomes the main version once approved."); Saved.NOTHING -> say("Nothing to save.")
            } } finally { loadRows() }
        } }
    fun closeBlocked() = ui.update { it.copy(blocked = null) }
    fun resolve(path: String, keepMine: Boolean) { val full = ui.value.repo ?: return
        ui.update { it.copy(blocked = null) }
        job("Sorting out ${Rules.name(path)}…") {
            if (keepMine) { val c = lib.keepAsCopy(full, path); say("Yours is now \"${Rules.name(c)}\". Save it to share it.") } else { lib.takeLatest(full, path); say("You have the latest version. Yours was set aside on this device.") }
            loadRows()
        } }

    // --- projects: new, fork, offer back ---
    fun create(name: String, desc: String, owner: String) = job("Creating…") { val r = lib.create(name, desc, owner); showCached(); app.pref("repo", r.fullName); ui.update { it.copy(repo = r.fullName, folder = "", selected = null) }; loadRows(); say("${r.name} is ready. Add files with +.") }
    fun fork() { val full = ui.value.repo ?: return; job("Making your copy…") { val f = lib.forge.fork(full); lib.refresh(); showCached(); app.pref("repo", f.fullName); ui.update { it.copy(repo = f.fullName, folder = "", selected = null) }; loadRows(); say("This is your own copy. The original doesn't change.") } }
    fun offer(title: String) { val full = ui.value.repo ?: return; job("Sending…") { lib.forge.offerFork(lib.repo(full), title, "Changes from ${lib.forge.login}"); say("Sent to the original project for approval.") } }

    // --- approvals ---
    fun loadChanges() = job("Looking for changes…") { val c = lib.changeRequests(); ui.update { it.copy(changes = c) } }
    fun approve(c: ChangeRequest, note: String) = job("Approving…") { say(lib.approve(c, note)); val l = lib.changeRequests(); ui.update { it.copy(changes = l) }; loadRows() }
    fun sendBack(c: ChangeRequest, note: String) = job("Sending back…") { lib.sendBack(c, note); say("Sent back to ${c.pull.author}."); val l = lib.changeRequests(); ui.update { it.copy(changes = l) } }
    fun withdraw(c: ChangeRequest) = job("Withdrawing…") { lib.withdraw(c); say("Withdrawn. Files saved from this device show as unsaved again."); val l = lib.changeRequests(); ui.update { it.copy(changes = l) }; loadRows() }
    /** The proposed version of one file, into the cache. */
    fun lookAt(ctx: Context, c: ChangeRequest, path: String) = job("Fetching ${Rules.name(path)}…") {
        val f = File(app.cacheDir, "review/${c.repo.replace('/', '_')}-${c.pull.headSha.take(10)}/$path"); f.parentFile!!.mkdirs()
        if (!f.exists()) { val t = File(f.path + Library.PART); lib.forge.download(c.repo, path, c.pull.headSha, t); t.renameTo(f) }
        val uri = FileProvider.getUriForFile(app, "${app.packageName}.files", f)
        withContext(Dispatchers.Main) {
            val i = Intent(Intent.ACTION_VIEW).setDataAndType(uri, CadProvider.mime(path)).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK).also { it.clipData = ClipData.newRawUri(null, uri) }
            try { ctx.startActivity(if (Rules.ext(path) in CadProvider.SOLIDCRAFT && hasSolidCraft()) i.setPackage(SOLIDCRAFT) else Intent.createChooser(i, null).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
            catch (e: android.content.ActivityNotFoundException) { throw LibraryError("No app here opens this kind of file.") }
        }
    }

    // --- newer versions of this app ---
    fun checkUpdate(tell: Boolean = false) = viewModelScope.launch(Dispatchers.IO) {
        val own = BuildConfig.UPDATE_SERVER.isNotEmpty() && app.account()?.server.equals(BuildConfig.UPDATE_SERVER, true)
        val r = runCatching { Forge.latest(BuildConfig.UPDATE_KIND, BuildConfig.UPDATE_SERVER, BuildConfig.UPDATE_REPO, if (own) app.token() else null) }
        val rel = r.getOrNull()?.takeIf { Rules.newer(it.version, BuildConfig.VERSION_NAME) }
        if (rel != null) ui.update { it.copy(update = rel) } else if (tell) say(if (r.isFailure) "Couldn't check for a newer version." else "No newer version is available.")
    }
    fun skipUpdate() = ui.update { it.copy(update = null) }
    fun install(ctx: Context, r: Release) { ui.update { it.copy(update = null) }
        job("Downloading ${r.version}…") {
            val f = File(app.cacheDir, "update.apk"); f.delete()
            val q = okhttp3.Request.Builder().url(r.apkUrl)
            if (BuildConfig.UPDATE_SERVER.isNotEmpty() && r.apkUrl.startsWith(BuildConfig.UPDATE_SERVER.trimEnd('/') + "/") && app.account()?.server.equals(BuildConfig.UPDATE_SERVER, true)) app.token()?.let { q.header("Authorization", "token $it") }
            Forge.http.newCall(q.build()).execute().use { a -> if (!a.isSuccessful) throw LibraryError("The download failed (${a.code})."); f.outputStream().use { o -> a.body.byteStream().copyTo(o) } }
            val uri = FileProvider.getUriForFile(app, "${app.packageName}.files", f)   // Android itself refuses a file that isn't signed with this app's key
            withContext(Dispatchers.Main) { ctx.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)) }
        } }

    fun hasSolidCraft() = app.packageManager.getLaunchIntentForPackage(SOLIDCRAFT) != null || runCatching { app.packageManager.getPackageInfo(SOLIDCRAFT, 0) }.isSuccess
    companion object { const val SOLIDCRAFT = "io.solidcraft"; val PREVIEWS = setOf("stl", "3mf", "svg", "png", "jpg", "jpeg", "webp", "md", "txt") }
}
