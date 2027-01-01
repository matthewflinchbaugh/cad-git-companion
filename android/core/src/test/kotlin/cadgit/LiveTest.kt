package cadgit
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/** Against a real Gitea. CADGIT_LIVE names a file: server, org, user A, token A, user B, token B (A: can push and approve; B: can write, not approve). */
class LiveTest {
    private fun ok(name: String, v: Boolean) { println((if (v) "PASS " else "FAIL ") + name); assertTrue(name, v) }
    private inline fun <reified T : Throwable> fails(f: () -> Unit): T { try { f() } catch (e: Throwable) { if (e is T) return e; throw e }; throw AssertionError("expected ${T::class.simpleName}") }
    @Test fun everything() {
        val c = System.getenv("CADGIT_LIVE"); assumeTrue(c != null)
        val (server, org, a, ta) = File(c!!).readLines(); val tb = File(c).readLines()[5]
        val dirA = Files.createTempDirectory("a").toFile(); val dirB = Files.createTempDirectory("b").toFile()
        val A = Library(Gitea(server, ta), dirA); val B = Library(Gitea(server, tb), dirB)
        A.refresh(); ok("signs in and lists", A.forge.login == a && org in A.orgs)
        val name = "Test ${System.currentTimeMillis()}"; val p = A.create(name, "", org).fullName; ok("creates project $p", p == "$org/${Rules.slug(name)}")
        ok("has the CAD rules", A.rows(p).none { it.path.startsWith(".git") } && A.forge.tree(p, "main").any { it.path == ".gitattributes" })
        fun put(l: Library, path: String, n: Int) = l.file(p, path).apply { parentFile.mkdirs(); writeBytes(ByteArray(n) { (it * 31 + n).toByte() }) }
        put(A, "Part.step", 3_000_000); put(A, "sub/Plate é.stl", 900); put(A, "Part.sc", 50)
        ok("sees new files", A.rows(p).filter { it.state == State.NEW }.size == 2 && A.rows(p).first { it.path == "Part.sc" }.state == State.LOCAL)
        ok("saves to main", A.save(p, "first", A.unsaved(p)) == Saved.PUSHED)
        A.file(p, "Part.step").setLastModified(1000); ok("identical file: nothing to save", A.save(p, "same", listOf("Part.step")) == Saved.NOTHING)
        ok("clean afterwards", A.unsaved(p).isEmpty() && A.rows(p).filter { it.sha != null && it.path != "README.md" }.all { it.state == State.CURRENT })
        ok("stored as large file with real size", String(A.forge.blob(p, A.rows(p).first { it.path == "Part.step" }.sha!!)).startsWith(POINTER))
        B.refresh(); ok("size known before download", B.rows(p).first { it.path == "Part.step" }.let { it.state == State.REMOTE && it.size == 3_000_000L })
        B.download(p, listOf("Part.step", "sub/Plate é.stl")); ok("same bytes for someone else", sha256(B.file(p, "Part.step")) == sha256(A.file(p, "Part.step")) && sha256(B.file(p, "sub/Plate é.stl")) == sha256(A.file(p, "sub/Plate é.stl")))
        // stale
        put(A, "Part.step", 1000); A.save(p, "second", listOf("Part.step")); ok("no lock left behind", A.forge.locks(p).isEmpty())
        ok("shows newer version", B.rows(p).first { it.path == "Part.step" }.state == State.OUTDATED)
        put(B, "Part.step", 2000); ok("shows conflict", B.rows(p).first { it.path == "Part.step" }.state == State.CONFLICT)
        fails<SaveBlocked> { B.save(p, "oops", listOf("Part.step")) }.let { ok("refuses to undo newer work", it.stale.single().who.isNotEmpty() && it.stale.single().message == "second") }
        fails<LibraryError> { B.download(p, listOf("Part.step")) }; ok("download never overwrites my edit", B.file(p, "Part.step").length() == 2000L)
        val copy = B.keepAsCopy(p, "Part.step"); ok("keeps mine as a copy", B.file(p, copy).length() == 2000L && B.file(p, "Part.step").length() == 1000L && B.unsaved(p) == listOf(copy))
        put(B, "Part.step", 2100); val kept = B.takeLatest(p, "Part.step"); ok("takes latest, keeps mine aside", kept.length() == 2100L && B.file(p, "Part.step").length() == 1000L)
        // race: the server itself refuses an old base
        fails<ForgeError> { B.forge.commit(p, "main", null, "x", listOf(Change("Part.step", B.file(p, copy), "0".repeat(40)))) }; ok("server refuses a wrong base too", true)
        // locks
        A.lock(p, "Part.step", auto = true); put(B, "Part.step", 2200)
        fails<SaveBlocked> { B.save(p, "x", listOf("Part.step")) }.let { ok("locked by someone else", it.locked.single().owner == a) }
        fails<LibraryError> { B.lock(p, "Part.step") }; put(A, "Part.step", 1500); A.save(p, "third", listOf("Part.step")); ok("lock from opening is given back", A.forge.locks(p).isEmpty())
        B.takeLatest(p, "Part.step")
        // rename export, delete, reference
        put(B, "Part (2).step", 1600); B.replaceWith(p, "Part (2).step", "Part.step"); ok("export becomes next version", B.unsaved(p) == listOf(copy, "Part.step").sorted())
        B.save(p, "from export", B.unsaved(p)); A.download(p, listOf("Part.step")); ok("and arrives", A.file(p, "Part.step").length() == 1600L)
        ok("deletes", A.save(p, "gone", emptyList(), listOf("sub/Plate é.stl")) == Saved.PUSHED && A.rows(p).none { it.path.startsWith("sub") })
        put(A, "_reference/x.step", 5); fails<LibraryError> { A.save(p, "x", listOf("_reference/x.step")) }; fails<LibraryError> { A.file(p, "../x") }; ok("originals and odd paths refused", true); A.removeLocal(p, listOf("_reference/x.step"))
        // big file
        put(A, "Big.stl", 60_000_000); A.save(p, "big", listOf("Big.stl")); B.download(p, listOf("Big.stl")); ok("60 MB file round trip", sha256(A.file(p, "Big.stl")) == sha256(B.file(p, "Big.stl")))
        // approvals
        Runtime.getRuntime().exec(arrayOf("curl", "-s", "-X", "POST", "-H", "Authorization: token $ta", "-H", "Content-Type: application/json", "-d",
            """{"rule_name":"main","enable_push":true,"enable_push_whitelist":true,"required_approvals":1,"enable_approvals_whitelist":true,"approvals_whitelist_username":["$a"],"protected_file_patterns":"_reference/**"}""", "$server/api/v1/repos/$p/branch_protections")).waitFor()
        put(B, "Part.step", 1700); ok("protected: goes for approval", B.save(p, "please", listOf("Part.step")) == Saved.PROPOSED)
        ok("waiting, and clean here", B.rows(p).first { it.path == "Part.step" }.let { it.waiting && it.state == State.CURRENT && it.lock != null })
        put(B, "Part.step", 1800); ok("second save joins it", B.save(p, "more", listOf("Part.step")) == Saved.PROPOSED && B.forge.pulls(p).size == 1)
        ok("main unchanged", A.rows(p).first { it.path == "Part.step" }.state == State.CURRENT)
        var cr = A.changeRequests().single { it.repo == p }; ok("approver sees it", cr.canApprove && !cr.mine && cr.problems.isEmpty() && cr.files.map { it.path } == listOf("Part.step"))
        A.sendBack(cr, "too thin"); cr = B.changeRequests().single { it.repo == p }; ok("sent back with reason", cr.status == "sent back" && "too thin" in cr.notes)
        put(B, "Part.step", 1900); B.save(p, "thicker", listOf("Part.step")); cr = A.changeRequests().single { it.repo == p }; ok("waiting again", cr.status == "waiting for approval")
        A.approve(cr, ""); A.download(p, listOf("Part.step")); ok("approved into main", A.file(p, "Part.step").length() == 1900L)
        ok("settled for the author", B.rows(p).first { it.path == "Part.step" }.let { !it.waiting && it.state == State.CURRENT && it.lock == null })
        ok("branch tidied", A.forge.tree(p, cr.pull.headRef).isEmpty())
        put(B, "Part.step", 2500); B.save(p, "never mind", listOf("Part.step")); B.withdraw(B.changeRequests().single { it.repo == p })
        ok("withdrawn work isn't lost", B.file(p, "Part.step").length() == 2500L && B.rows(p).first { it.path == "Part.step" }.let { it.state == State.CHANGED && it.lock == null })
        put(A, "Part.step", 2600); A.save(p, "own", listOf("Part.step")); A.approve(A.changeRequests().single { it.repo == p }, ""); ok("self-approval", A.rows(p).first { it.path == "Part.step" }.let { it.state == State.CURRENT && !it.waiting })
        ok("history", A.forge.history(p, "main", "Part.step").isNotEmpty()); ok("offline memory", Library(Gitea("http://127.0.0.1:1", "x"), dirA).let { it.repos.isNotEmpty() && it.knownPaths(p).contains("Part.step") && it.unsaved(p).isEmpty() })
        dirA.deleteRecursively(); dirB.deleteRecursively()
    }
}
