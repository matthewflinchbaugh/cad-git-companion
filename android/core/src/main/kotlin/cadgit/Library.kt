package cadgit

import kotlinx.serialization.json.*
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors

class LibraryError(message: String) : Exception(message)
data class Stale(val path: String, val who: String, val date: String, val message: String)
/** A save that would undo newer work or touch a file someone else has locked. */
class SaveBlocked(val stale: List<Stale>, val locked: List<Lock>) : Exception(
    (stale.map { "${it.path}: a newer version was saved by ${it.who.ifEmpty { "someone" }}" } + locked.map { "${it.path}: locked by ${it.owner}" }).joinToString("\n"))

enum class State(val label: String) {
    REMOTE("not downloaded"), CURRENT("up to date"), CHANGED("changed"), OUTDATED("newer version available"),
    CONFLICT("changed, but a newer version exists"), NEW("new, not saved yet"), LOCAL("only on this device"), REFERENCE("read-only original")
}
data class Row(val path: String, val state: State, val size: Long, val sha: String?, val lock: Lock?, val waiting: Boolean) {
    val onDevice get() = state != State.REMOTE && !(state == State.REFERENCE && sha == null)
    val unsaved get() = state == State.CHANGED || state == State.CONFLICT || state == State.NEW
}
enum class Saved { NOTHING, PUSHED, PROPOSED }
data class ChangeRequest(val repo: String, val pull: Pull, val mine: Boolean, val canApprove: Boolean, val status: String,
                         val notes: String, val files: List<PullFile>, val problems: List<String>)

/** What the index remembers about a file on this device. [base]: the server version it started from (null: new). */
private data class Entry(val base: String?, val hash: String, val size: Long, val time: Long, val autoLock: Boolean = false,
                         val proposal: Int = 0, val beforeProposal: String? = null)

/** Projects on the server and their files on this device, with the desktop app's rules for saving. */
class Library(val forge: Forge, private val root: File) {
    @Volatile var repos: List<Repo> = emptyList(); private set
    @Volatile var orgs: List<String> = emptyList(); private set
    private val files = File(root, "files")
    private val meta = File(root, "meta").apply { mkdirs() }
    private val guards = ConcurrentHashMap<String, Any>()
    private fun guard(full: String) = guards.getOrPut(full) { Any() }

    init { loadCache() }

    // --- projects ---
    fun refresh() {
        forge.me()
        repos = forge.repos().sortedBy { it.fullName.lowercase() }
        orgs = runCatching { forge.orgs() }.getOrDefault(orgs).sortedBy { it.lowercase() }
        write(File(meta, "projects.json"), buildJsonObject {
            putJsonArray("orgs") { orgs.forEach { add(it) } }
            putJsonArray("repos") { repos.forEach { r -> addJsonObject {
                put("full", r.fullName); put("owner", r.owner); put("name", r.name); put("desc", r.description); put("fork", r.fork); put("parent", r.parent)
                put("clone", r.cloneUrl); put("web", r.htmlUrl); put("updated", r.updated); put("branch", r.branch) } } }
        })
    }
    private fun loadCache() {
        val j = read(File(meta, "projects.json")) ?: return
        orgs = j.o("orgs").list().map { it.jsonPrimitive.content }
        repos = j.o("repos").list().map { Repo(it.s("full"), it.s("owner"), it.s("name"), it.s("desc"), it.b("fork"), it.s("parent").ifEmpty { null }, it.s("clone"), it.s("web"), it.s("updated"), it.s("branch")) }
    }
    fun repo(full: String) = repos.firstOrNull { it.fullName == full } ?: throw LibraryError("$full isn't in the library any more. Refresh the list.")

    // --- files on this device ---
    fun dir(full: String) = File(files, enc(full))
    fun file(full: String, path: String): File {
        val d = dir(full).canonicalFile; val f = File(d, path).canonicalFile
        if (!f.path.startsWith(d.path + File.separator) || path.split('/').any { it == ".git" }) throw LibraryError("That file name isn't allowed: $path")
        return f
    }
    fun localPaths(full: String): List<String> {
        val d = dir(full)
        return d.walkTopDown().filter { it.isFile && !it.name.endsWith(PART) }.map { it.relativeTo(d).invariantSeparatorsPath }.sorted().toList()
    }
    fun hasLocal(full: String) = dir(full).walkTopDown().any { it.isFile }
    /** Paths known from the last look at the server, for the file screens of other apps. */
    fun knownPaths(full: String): List<String> = (read(File(meta, "paths-${enc(full)}.json")).o("paths").list().map { it.jsonPrimitive.content } + localPaths(full)).distinct().sorted()

    private fun indexFile(full: String) = File(meta, "index-${enc(full)}.json")
    private fun index(full: String): MutableMap<String, Entry> =
        (read(indexFile(full)) ?: JsonObject(emptyMap())).mapValuesTo(linkedMapOf()) { (_, v) ->
            Entry(v.s("base").ifEmpty { null }, v.s("hash"), v.n("size"), v.n("time"), v.b("auto"), v.n("pr").toInt(), v.s("prBase").ifEmpty { null })
        }
    private fun putIndex(full: String, ix: Map<String, Entry>) = write(indexFile(full), buildJsonObject {
        ix.forEach { (k, e) -> putJsonObject(k) {
            put("base", e.base); put("hash", e.hash); put("size", e.size); put("time", e.time); put("auto", e.autoLock); put("pr", e.proposal); put("prBase", e.beforeProposal) } }
    })
    private fun changed(f: File, e: Entry?): Boolean = e == null || e.hash.isEmpty() || f.length() != e.size || (f.lastModified() != e.time && sha256(f) != e.hash)

    /** Unsaved files, from this device alone (no server needed). */
    fun unsaved(full: String): List<String> {
        val ix = index(full)
        return localPaths(full).filter { !Rules.isNative(it) && !Rules.isReference(it) && changed(file(full, it), ix[it]) }
    }
    fun allUnsaved(): Map<String, List<String>> = repos.filter { dir(it.fullName).isDirectory }.associate { it.fullName to unsaved(it.fullName) }.filterValues { it.isNotEmpty() }

    // --- a project as it looks to me: main, plus my own change that's waiting for approval ---
    private class View(val main: List<TreeFile>, val pull: Pull?, val mine: Map<String, String?>) {
        val sha: Map<String, String> = (main.associate { it.path to it.sha as String? } + mine).filterValues { it != null }.mapValues { it.value!! }
    }
    private fun prefix() = "mobile/${forge.login}-"
    private fun myPull(r: Repo): Pull? = forge.pulls(r.fullName).firstOrNull { it.headRef.startsWith(prefix()) && it.headRepo == r.fullName }
    private fun view(r: Repo): View {
        val main = forge.tree(r.fullName, r.branch)
        val pr = myPull(r) ?: return View(main, null, emptyMap())
        val theirs = forge.tree(r.fullName, pr.headSha).associate { it.path to it.sha }
        return View(main, pr, forge.pullFiles(r.fullName, pr.number).flatMap { listOf(it.path, it.old) }.distinct().associateWith { theirs[it] })
    }

    fun rows(full: String): List<Row> {
        val r = repo(full)
        settleProposals(r)
        val v = view(r); val locks = forge.locks(full).associateBy { it.path }
        write(File(meta, "paths-${enc(full)}.json"), buildJsonObject { putJsonArray("paths") { v.sha.keys.forEach { add(it) } } })
        val sizes = sizes(full, v.main)
        return synchronized(guard(full)) {
            val ix = index(full); val local = localPaths(full).toSet()
            (v.sha.keys + local).distinct().filterNot { it.startsWith(".git") }.sortedBy { it.lowercase() }.map { p ->
                val sha = v.sha[p]; val e = ix[p]; val here = p in local
                val f = if (here) file(full, p) else null
                val mod = f != null && changed(f, e)
                val st = when {
                    !here -> if (Rules.isReference(p)) State.REFERENCE else State.REMOTE
                    Rules.isReference(p) -> State.REFERENCE
                    Rules.isNative(p) && sha == null -> State.LOCAL
                    mod && sha == null && e?.base == null -> State.NEW
                    mod && sha == e?.base -> State.CHANGED
                    mod -> State.CONFLICT
                    sha != e?.base -> State.OUTDATED
                    else -> State.CURRENT
                }
                Row(p, st, f?.length() ?: sizes[p] ?: 0, sha, locks[p], p in v.mine)
            }
        }
    }

    /** Real sizes: the server only knows the small pointer of a large file. */
    private fun sizes(full: String, tree: List<TreeFile>): Map<String, Long> {
        val store = File(meta, "sizes.json")
        val cache = ConcurrentHashMap<String, Long>(); synchronized(meta) { read(store)?.forEach { (k, v) -> cache[k] = v.jsonPrimitive.long } }
        val todo = tree.filter { it.size in 100..200 && !cache.containsKey(it.sha) }
        if (todo.isNotEmpty()) {
            val pool = Executors.newFixedThreadPool(8)
            try {
                todo.map { t -> pool.submit { runCatching {
                    val s = String(forge.blob(full, t.sha)); cache[t.sha] = if (s.startsWith(POINTER)) Regex("size (\\d+)").find(s)!!.groupValues[1].toLong() else -1
                } } }.forEach { it.get() }
            } finally { pool.shutdown() }
            synchronized(meta) { write(store, JsonObject(cache.mapValues { JsonPrimitive(it.value) })) }
        }
        return tree.associate { it.path to (cache[it.sha]?.takeIf { s -> s >= 0 } ?: it.size) }
    }

    /** Download files (the newest version I can see). Files changed here are never overwritten. */
    fun download(full: String, paths: List<String>, progress: (Int, String) -> Unit = { _, _ -> }) {
        val r = repo(full); val v = view(r)
        paths.forEachIndexed { i, p ->
            progress(i, p)
            val sha = v.sha[p] ?: throw LibraryError("$p isn't on the server any more.")
            val f = file(full, p)
            val e = synchronized(guard(full)) { index(full)[p] }
            if (f.exists() && changed(f, e)) throw LibraryError("$p has changes on this device that aren't saved yet.")
            if (f.exists() && e?.base == sha) return@forEachIndexed
            f.parentFile!!.mkdirs()
            val tmp = File(f.path + PART)
            forge.download(full, p, if (p in v.mine) v.pull!!.headSha else r.branch, tmp)
            synchronized(guard(full)) {
                if (f.exists() && changed(f, e)) { tmp.delete(); throw LibraryError("$p was changed while it was downloading, so it was left alone.") }
                if (!tmp.renameTo(f)) throw LibraryError("Can't write $p. Is the device full?")
                mark(full, p, sha, proposal = if (p in v.mine) v.pull!!.number else 0, before = v.main.firstOrNull { it.path == p }?.sha, auto = e?.autoLock ?: false)
            }
        }
    }
    private fun mark(full: String, p: String, sha: String?, proposal: Int = 0, before: String? = null, auto: Boolean = false) {
        val f = file(full, p); val ix = index(full)
        ix[p] = Entry(sha, sha256(f), f.length(), f.lastModified(), auto, proposal, before); putIndex(full, ix)
    }

    fun removeLocal(full: String, paths: List<String>) = synchronized(guard(full)) {
        val ix = index(full)
        paths.forEach { file(full, it).delete(); ix.remove(it) }
        putIndex(full, ix)
        dir(full).walkBottomUp().filter { it.isDirectory && it.list()?.isEmpty() == true }.forEach { it.delete() }
    }

    // --- locks ---
    /** Lock the design in all its formats. [auto]: taken by opening it, so a direct save gives it back. */
    fun lock(full: String, path: String, auto: Boolean = false) {
        val set = Rules.designSet(forge.tree(full, repo(full).branch).map { it.path }, path)
        takeLocks(full, set)
        if (auto) synchronized(guard(full)) { val ix = index(full); ix[path]?.let { ix[path] = it.copy(autoLock = true); putIndex(full, ix) } }
    }
    private fun takeLocks(full: String, set: List<String>): List<String> {
        val now = forge.locks(full).associateBy { it.path }
        set.mapNotNull { now[it] }.firstOrNull { it.owner != forge.login }?.let { throw LibraryError("${it.path} is locked by ${it.owner}.") }
        val done = mutableListOf<String>()
        try { set.filter { it !in now }.forEach { forge.lock(full, it); done += it } } catch (e: ForgeError) {
            if (e.status == 404 || e.status == 501) return done   // a server without file locks
            release(full, done); throw e
        }
        return done
    }
    private fun release(full: String, paths: Collection<String>) {
        if (paths.isEmpty()) return
        runCatching { forge.locks(full).filter { it.path in paths && it.owner == forge.login }.forEach { l -> runCatching { forge.unlock(full, l.id, false) } } }
    }
    fun unlock(full: String, path: String) {
        val set = Rules.designSet(forge.tree(full, repo(full).branch).map { it.path }, path)
        val mine = forge.locks(full).filter { it.path in set && it.owner == forge.login }
        if (mine.isEmpty()) throw LibraryError("You haven't locked $path.")
        mine.forEach { forge.unlock(full, it.id, false) }
    }
    fun breakLock(full: String, path: String) {
        if (!forge.canApprove(full)) throw LibraryError("Only approvers can break someone else's lock.")
        forge.locks(full).filter { it.path == path }.forEach { forge.unlock(full, it.id, true) }
    }

    // --- saving ---
    fun needsApproval(r: Repo) = r.owner != forge.login && !forge.canPush(r.fullName, r.branch)

    fun save(full: String, message: String, paths: List<String>, deletes: List<String> = emptyList()): Saved {
        if (message.isBlank()) throw LibraryError("Say what changed before saving.")
        val r = repo(full)
        (paths + deletes).firstOrNull { Rules.isReference(it) }?.let { throw LibraryError("$it is a read-only original and can't be changed. Save a STEP copy instead.") }
        val shared = paths.filterNot { Rules.isNative(it) }
        val send = synchronized(guard(full)) { val ix = index(full); shared.filter { ix[it].let { e -> e?.base == null || e.hash.isEmpty() || sha256(file(full, it)) != e.hash } } }
        if (send.isEmpty() && shared.isNotEmpty() && deletes.isEmpty()) return Saved.NOTHING   // the same as the version on the server
        if (send.isEmpty() && deletes.isEmpty()) { if (paths.isEmpty()) return Saved.NOTHING; throw LibraryError("Only STEP files are shared. SolidCraft and Fusion files stay on this device: export a STEP copy instead.") }
        val v = view(r); val ix = synchronized(guard(full)) { index(full) }
        // refuse to undo a newer version
        val stale = send.filter { v.sha[it] != ix[it]?.base } + deletes.filter { ix[it] != null && v.sha[it] != ix[it]?.base }
        val names = v.sha.keys
        val need = (send + deletes).filter { Rules.isLockable(it) && it in names }.flatMap { Rules.designSet(names, it) }.distinct()
        val blocked = forge.locks(full).filter { it.path in need && it.owner != forge.login }
        if (stale.isNotEmpty() || blocked.isNotEmpty()) throw SaveBlocked(stale.map { p ->
            val c = runCatching { forge.history(full, r.branch, p).firstOrNull() }.getOrNull()
            Stale(p, c?.author ?: "", c?.date ?: "", c?.message?.lineSequence()?.firstOrNull() ?: "")
        }, blocked)
        val taken = takeLocks(full, need)
        // work from a fixed copy, so a file changed during the upload can't be mistaken for saved
        val work = File(root, "sending/${System.nanoTime()}").apply { mkdirs() }
        try {
            val copies = send.mapIndexed { i, p -> val c = File(work, "$i"); synchronized(guard(full)) { file(full, p).copyTo(c) }; p to c }.toMap()
            val changes = send.map { Change(it, copies[it], ix[it]?.base) } + deletes.map { Change(it, null, v.sha[it] ?: throw LibraryError("$it isn't on the server.")) }
            val text = message.trim()
            var proposed = v.pull != null || needsApproval(r)
            if (!proposed) try { forge.commit(full, r.branch, null, text, changes) } catch (e: ForgeError) {
                if (e.status != 403 || !e.message!!.contains("protect", true)) throw e
                proposed = true   // main turned out to be protected
            }
            val ref: String; var number = 0
            if (proposed) {
                val line = "- $text  (${(send + deletes).joinToString()})"
                if (v.pull != null) {
                    ref = v.pull.headRef; number = v.pull.number
                    forge.commit(full, ref, null, text, changes)
                    runCatching { forge.editPull(full, number, v.pull.body.trimEnd() + "\n" + line) }
                } else {
                    ref = prefix() + SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
                    forge.commit(full, ref, r.branch, text, changes)
                    number = try { forge.createPull(full, ref, r.branch, text, "Changes from ${forge.login}, waiting for approval:\n\n$line").number }
                    catch (e: Exception) { runCatching { forge.deleteBranch(full, ref) }; throw e }   // nothing half-sent: the files stay "changed"
                }
            } else ref = r.branch
            val now = forge.tree(full, ref).associate { it.path to it.sha }
            synchronized(guard(full)) {
                val nx = index(full)
                for ((p, c) in copies) {
                    val before = if (proposed) (ix[p]?.takeIf { it.proposal == number }?.beforeProposal ?: v.main.firstOrNull { it.path == p }?.sha) else null
                    nx[p] = Entry(now[p], sha256(c), c.length(), if (file(full, p).lastModified() == c.lastModified()) c.lastModified() else 0, proposed && (ix[p]?.autoLock ?: false), if (proposed) number else 0, before)
                }
                deletes.forEach { file(full, it).delete(); nx.remove(it) }
                putIndex(full, nx)
            }
            if (!proposed) release(full, taken + send.filter { ix[it]?.autoLock == true }.flatMap { Rules.designSet(names, it) })
            else rememberLocks(full, number, need)
            return if (proposed) Saved.PROPOSED else Saved.PUSHED
        } catch (e: Exception) { release(full, taken); throw e } finally { work.deleteRecursively() }
    }

    /** Keep my version beside the newer one, and go back to the newer one under the old name. Returns the copy's path. */
    fun keepAsCopy(full: String, path: String): String {
        val f = file(full, path); val day = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date()); var n = 1; var to: File
        do { to = File(f.parentFile, "${f.nameWithoutExtension} (${forge.login} $day${if (n > 1) " $n" else ""}).${f.extension}"); n++ } while (to.exists())
        synchronized(guard(full)) { if (!f.renameTo(to)) throw LibraryError("Couldn't make the copy."); val ix = index(full); ix.remove(path); putIndex(full, ix) }
        if (path in view(repo(full)).sha) download(full, listOf(path))
        return to.relativeTo(dir(full).canonicalFile).invariantSeparatorsPath
    }
    /** Put the server's version back. My edit is kept aside in [root]/discarded. */
    fun takeLatest(full: String, path: String): File {
        val f = file(full, path)
        val keep = File(root, "discarded/${SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())}/${enc(full)}/$path")
        f.copyTo(keep, overwrite = true)
        synchronized(guard(full)) { f.delete(); val ix = index(full); ix.remove(path); putIndex(full, ix) }
        if (path in view(repo(full)).sha) download(full, listOf(path))
        return keep
    }
    /** A new file that is really the next version of one already here ("Part (2).step" for "Part.step"). */
    fun replaceWith(full: String, newPath: String, oldPath: String) {
        if (!file(full, oldPath).exists()) download(full, listOf(oldPath))
        synchronized(guard(full)) {
            file(full, newPath).copyTo(file(full, oldPath), overwrite = true)
            file(full, newPath).delete(); val ix = index(full); ix.remove(newPath); putIndex(full, ix)
        }
    }

    // --- changes waiting for approval ---
    private val lockStore = File(meta, "pending-locks.json")
    private fun rememberLocks(full: String, n: Int, paths: List<String>) = synchronized(meta) {
        val j = (read(lockStore) ?: JsonObject(emptyMap())).toMutableMap(); val k = "$full#$n"
        j[k] = JsonArray((j[k].list().map { it.jsonPrimitive.content } + paths).distinct().map { JsonPrimitive(it) }); write(lockStore, JsonObject(j))
    }
    /** When my change was approved or withdrawn: give its locks back, and show withdrawn work as "changed" again. */
    private fun settleProposals(r: Repo) {
        val full = r.fullName
        val numbers = synchronized(guard(full)) { index(full).values.map { it.proposal }.filter { it > 0 } } + synchronized(meta) { (read(lockStore) ?: emptyMap<String, JsonElement>()).keys.filter { it.substringBeforeLast('#') == full }.map { it.substringAfterLast('#').toInt() } }
        for (n in numbers.distinct()) {
            val p = forge.pull(full, n); if (p.open) continue
            synchronized(guard(full)) {
                val ix = index(full)
                ix.filterValues { it.proposal == n }.forEach { (k, e) -> ix[k] = if (p.merged) e.copy(proposal = 0, beforeProposal = null, autoLock = false) else e.copy(base = e.beforeProposal, hash = "", proposal = 0, beforeProposal = null) }
                putIndex(full, ix)
            }
            val locks = synchronized(meta) { val j = (read(lockStore) ?: JsonObject(emptyMap())).toMutableMap(); val l = j.remove("$full#$n").list().map { it.jsonPrimitive.content }; write(lockStore, JsonObject(j)); l }
            release(full, locks)
        }
    }

    fun changeRequests(): List<ChangeRequest> = forge.reposWithPulls().filter { full -> repos.any { it.fullName == full } }.flatMap { full ->
        val can = runCatching { forge.canApprove(full) }.getOrDefault(false)
        forge.pulls(full).map { request(full, it, can) }
    }.sortedByDescending { it.pull.updated }

    private fun request(full: String, p: Pull, can: Boolean): ChangeRequest {
        val rev = forge.reviews(full, p.number).filterNot { it.dismissed }
        val back = rev.filter { it.state == "REQUEST_CHANGES" && it.commit == p.headSha }
        val files = forge.pullFiles(full, p.number)
        val status = if (back.isNotEmpty()) "sent back" else if (rev.any { it.state == "APPROVED" }) "approved" else "waiting for approval"
        return ChangeRequest(full, p, p.author == forge.login, can, status, back.joinToString("\n") { "${it.user}: ${it.body}" }, files, problems(full, p, files))
    }
    private fun problems(full: String, p: Pull, files: List<PullFile>): List<String> {
        val out = mutableListOf<String>()
        // Right after a save the server answers "no" until it has finished checking, so ask again before believing it.
        var ok = p.mergeable; var tries = 0
        while (ok == false && tries++ < 6) { Thread.sleep(1000); ok = forge.pull(full, p.number).mergeable }
        if (ok == false) out += "It conflicts with newer changes on main."
        if (p.base.isNotEmpty()) {
            val old = forge.tree(full, p.base).associate { it.path to it.sha }; val now = forge.tree(full, repo(full).branch).associate { it.path to it.sha }
            files.filter { it.status != "added" && it.old in old && old[it.old] != now[it.old] }.forEach { out += "${it.old} was changed on main after this was started. Approving would undo that; send it back instead." }
        }
        return out
    }
    fun approve(c: ChangeRequest, note: String): String {
        if (!forge.canApprove(c.repo)) throw LibraryError("Only approvers can approve changes in this project.")
        val p = forge.pull(c.repo, c.pull.number); val files = forge.pullFiles(c.repo, p.number)
        if (p.headSha != c.pull.headSha) throw LibraryError("The author changed this after you opened it. Refresh and look again.")
        problems(c.repo, p, files).takeIf { it.isNotEmpty() }?.let { throw LibraryError("Not approved:\n" + it.joinToString("\n")) }
        if (c.mine) {
            forge.comment(c.repo, p.number, "Self-approved by ${forge.login}." + if (note.isBlank()) "" else "\n\n$note")
            try { forge.merge(c.repo, p.number, p.title + " (self-approved)", note, true) }
            catch (e: ForgeError) { throw LibraryError("The server didn't let you approve your own change. Ask another approver.\n\n${e.message}") }
        } else { forge.review(c.repo, p.number, true, note.ifBlank { "Approved" }); forge.merge(c.repo, p.number, p.title, note, false) }
        val paths = files.map { it.path }.toSet()
        runCatching { forge.locks(c.repo).filter { it.path in paths && it.owner == p.author }.forEach { l -> runCatching { forge.unlock(c.repo, l.id, l.owner != forge.login) } } }
        if (p.headRef.startsWith("mobile/") && p.headRepo == c.repo) runCatching { forge.deleteBranch(c.repo, p.headRef) }
        return "Approved. The main version is updated."
    }
    fun sendBack(c: ChangeRequest, note: String) {
        if (note.isBlank()) throw LibraryError("Say why it's going back, so the author knows what to change.")
        forge.review(c.repo, c.pull.number, false, note.trim())
    }
    fun withdraw(c: ChangeRequest) { forge.closePull(c.repo, c.pull.number); settleProposals(repo(c.repo)) }

    // --- new projects and files ---
    fun create(name: String, description: String, owner: String?): Repo {
        val want = Rules.slug(name); val org = owner?.takeIf { it != forge.login }
        val full = "${org ?: forge.login}/$want"
        if (repos.any { it.fullName.equals(full, true) }) throw LibraryError("$full already exists.")
        val r = forge.createRepo(want, description.ifBlank { name }, org)
        val a = File.createTempFile("attr", null, root.apply { mkdirs() }); val g = File.createTempFile("ign", null, root)
        try {
            a.writeText(Rules.GITATTRIBUTES); g.writeText(Rules.GITIGNORE)
            forge.commit(r.fullName, r.branch, null, "New CAD project", listOf(Change(".gitattributes", a, null), Change(".gitignore", g, null)))
        } finally { a.delete(); g.delete() }
        refresh()
        return repo(r.fullName)
    }

    private fun read(f: File): JsonObject? = synchronized(f.path.intern()) { runCatching { Json.parseToJsonElement(f.readText()).jsonObject }.getOrNull() }
    private fun write(f: File, j: JsonObject) = synchronized(f.path.intern()) {
        val t = File(f.path + ".tmp"); t.writeText(j.toString()); if (!t.renameTo(f)) throw LibraryError("Can't write to this device's storage.")
    }
    companion object { const val PART = ".cadgit-part" }
}
