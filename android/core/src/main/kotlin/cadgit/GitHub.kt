package cadgit

import kotlinx.serialization.json.*
import okhttp3.Request
import java.io.File
import java.util.Base64

class GitHub(server: String, token: String) : Forge(server.ifBlank { "https://github.com" }, token) {
    override val label = "GitHub"
    private val dotcom = this.server.substringAfter("://").lowercase().removePrefix("www.") == "github.com"
    override val api = if (dotcom) "https://api.github.com" else "${this.server}/api/v3"
    override val tokenPage = "${this.server}/settings/tokens"
    override val pageSize = 100
    override val pageParam = "per_page"
    override fun auth(b: Request.Builder) { b.header("Authorization", "Bearer $token").header("X-GitHub-Api-Version", "2022-11-28") }

    private fun repo(d: JsonElement) = Repo(d.s("full_name"), d.o("owner").s("login"), d.s("name"), d.s("description"), d.b("fork"),
        d.o("parent").s("full_name").ifEmpty { null }, d.s("clone_url"), d.s("html_url"), d.s("updated_at"), d.s("default_branch").ifEmpty { "main" })
    private fun pull(d: JsonElement?) = Pull(d.n("number").toInt(), d.s("title"), d.s("body"), d.s("state") == "open", d.s("html_url"),
        d.o("user").s("login"), d.s("created_at"), d.s("updated_at"), (d.o("mergeable") as? JsonPrimitive)?.booleanOrNull, d.o("head").s("ref"),
        d.o("head").s("sha"), d.o("head").o("repo").s("full_name"), d.o("base").s("sha"), d.o("merged_at") != null)

    override fun me(): String { login = req("GET", "/user").s("login"); return login }
    override fun orgs() = paged("/user/orgs").map { it.s("login") }
    override fun repos() = paged("/user/repos?affiliation=owner,collaborator,organization_member&sort=full_name").map(::repo)
    override fun repo(full: String) = repo(req("GET", "/repos/$full")!!)
    override fun createRepo(name: String, description: String, org: String?) =
        repo(req("POST", if (org != null) "/orgs/${enc(org)}/repos" else "/user/repos") { put("name", name); put("description", description); put("auto_init", true); put("private", true) }!!)
    override fun fork(full: String) = repo(req("POST", "/repos/$full/forks") { put("default_branch_only", true) }!!)
    override fun tree(full: String, ref: String): List<TreeFile> {
        val d = orIf<JsonElement?>(setOf(404, 409), null) { req("GET", "/repos/$full/git/trees/${enc(ref)}?recursive=1") }
        if (d.b("truncated")) throw ForgeError("This project has too many files for GitHub to list in one go.")
        return d.o("tree").list().filter { it.s("type") == "blob" }.map { TreeFile(it.s("path"), it.n("size"), it.s("sha")) }
    }
    override fun blob(full: String, sha: String): ByteArray = Base64.getMimeDecoder().decode(req("GET", "/repos/$full/git/blobs/$sha").s("content"))
    override fun download(full: String, path: String, ref: String, to: File) =
        saveResolved(full, call("GET", "$api/repos/$full/contents/${encPath(path)}?ref=${enc(ref)}", null, mapOf("Accept" to "application/vnd.github.raw")), to)
    private fun perms(full: String) = req("GET", "/repos/$full").o("permissions")
    override fun canPush(full: String, branch: String): Boolean {
        val b = orIf<JsonElement?>(setOf(404), null) { req("GET", "/repos/$full/branches/${enc(branch)}") } ?: return true
        val p = perms(full)
        if (!p.b("push") && !p.b("admin")) return false
        if (!b.b("protected") || p.b("admin")) return true
        if (b.o("protection").o("required_pull_request_reviews") != null) return false
        // 404: no review rule. 403: can't tell, so assume reviews are required.
        return try { req("GET", "/repos/$full/branches/${enc(branch)}/protection/required_pull_request_reviews"); false }
        catch (e: ForgeError) { if (e.status == 404) true else if (e.status == 403) false else throw e }
    }
    override fun canApprove(full: String) = perms(full).let { it.b("admin") || it.b("maintain") || it.b("push") }
    override fun reposWithPulls() = (paged("/search/issues?q=${enc("is:pr is:open archived:false user:$login")}") + paged("/search/issues?q=${enc("is:pr is:open archived:false involves:$login")}"))
        .map { it.s("repository_url").substringAfter("/repos/") }.toSet()
    override fun pulls(full: String) = paged("/repos/$full/pulls?state=open").map { pull(it) }
    override fun pull(full: String, n: Int) = pull(req("GET", "/repos/$full/pulls/$n"))
    override fun pullFiles(full: String, n: Int) = paged("/repos/$full/pulls/$n/files").map { PullFile(it.s("filename"), it.s("status"), it.s("previous_filename").ifEmpty { it.s("filename") }) }
    override fun reviews(full: String, n: Int) = paged("/repos/$full/pulls/$n/reviews").map {
        val st = it.s("state")
        Review(if (st == "CHANGES_REQUESTED") "REQUEST_CHANGES" else if (st == "APPROVED") st else "COMMENT", it.s("body"), it.o("user").s("login"), it.s("commit_id"), st == "DISMISSED")
    }
    override fun review(full: String, n: Int, approve: Boolean, body: String) { req("POST", "/repos/$full/pulls/$n/reviews") { put("event", if (approve) "APPROVE" else "REQUEST_CHANGES"); put("body", body) } }
    override fun merge(full: String, n: Int, title: String, message: String, force: Boolean) { req("PUT", "/repos/$full/pulls/$n/merge") { put("merge_method", "merge"); put("commit_title", title); put("commit_message", message) } }
    override fun comment(full: String, n: Int, body: String) { req("POST", "/repos/$full/issues/$n/comments") { put("body", body) } }
    override fun closePull(full: String, n: Int) { req("PATCH", "/repos/$full/pulls/$n") { put("state", "closed") } }
    override fun editPull(full: String, n: Int, body: String) { req("PATCH", "/repos/$full/pulls/$n") { put("body", body) } }
    override fun createPull(full: String, head: String, base: String, title: String, body: String) =
        pull(req("POST", "/repos/$full/pulls") { put("base", base); put("head", head); put("title", title); put("body", body) })
    override fun offerFork(fork: Repo, title: String, body: String): String {
        val parent = fork.parent ?: repo(fork.fullName).parent ?: throw ForgeError("This project isn't a fork.")
        return createPull(parent, "${fork.owner}:${fork.branch}", repo(parent).branch, title, body).url
    }
    override fun commit(full: String, branch: String, from: String?, message: String, changes: List<Change>) {
        val head = req("GET", "/repos/$full/git/ref/heads/${encPath(from ?: branch)}").o("object").s("sha")
        val baseTree = req("GET", "/repos/$full/git/commits/$head").o("tree").s("sha")
        val tree = tree(full, head)
        checkBases(tree, changes)
        val attrs = attributes(full, tree)
        val entries = changes.map { c ->
            val sha = c.file?.let { f ->
                if (Rules.isLfs(attrs, c.path)) { val p = lfsUpload(full, f); req("POST", "/repos/$full/git/blobs") { put("content", p); put("encoding", "utf-8") } }
                else req("POST", "/repos/$full/git/blobs", StreamedJson(listOf("{\"encoding\":\"base64\",\"content\":\"", f, "\"}")))
            }?.s("sha")
            buildJsonObject { put("path", c.path); put("mode", "100644"); put("type", "blob"); put("sha", sha?.let { JsonPrimitive(it) } ?: JsonNull) }
        }
        val newTree = req("POST", "/repos/$full/git/trees") { put("base_tree", baseTree); put("tree", JsonArray(entries)) }.s("sha")
        val commit = req("POST", "/repos/$full/git/commits") { put("message", message); put("tree", newTree); putJsonArray("parents") { add(head) } }.s("sha")
        if (from != null) req("POST", "/repos/$full/git/refs") { put("ref", "refs/heads/$branch"); put("sha", commit) }
        else req("PATCH", "/repos/$full/git/refs/heads/${encPath(branch)}") { put("sha", commit); put("force", false) }   // refused if the branch moved meanwhile
    }
    override fun history(full: String, ref: String, path: String?) =
        orIf(setOf(404, 409), emptyList()) { req("GET", "/repos/$full/commits?sha=${enc(ref)}&per_page=50" + (path?.let { "&path=${enc(it)}" } ?: "")).list() }
            .map { Commit(it.s("sha"), it.o("commit").s("message"), it.o("commit").o("author").s("name"), it.o("commit").o("author").s("date")) }
    override fun deleteBranch(full: String, branch: String) { req("DELETE", "/repos/$full/git/refs/heads/${encPath(branch)}") }
}
