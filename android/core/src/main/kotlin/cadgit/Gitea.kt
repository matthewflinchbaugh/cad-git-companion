package cadgit

import kotlinx.serialization.json.*
import okhttp3.Request
import java.io.File
import java.util.Base64

class Gitea(server: String, token: String, private val approverTeam: String = "") : Forge(server, token) {
    override val label = "Gitea / Forgejo"
    override val api = "${this.server}/api/v1"
    override val tokenPage = "${this.server}/user/settings/applications"
    override fun auth(b: Request.Builder) { b.header("Authorization", "token $token") }

    private fun repo(d: JsonElement) = Repo(d.s("full_name"), d.o("owner").s("login"), d.s("name"), d.s("description"), d.b("fork"),
        d.o("parent").s("full_name").ifEmpty { null }, d.s("clone_url"), d.s("html_url"), d.s("updated_at"), d.s("default_branch").ifEmpty { "main" })
    private fun pull(d: JsonElement?) = Pull(d.n("number").toInt(), d.s("title"), d.s("body"), d.s("state") == "open", d.s("html_url"),
        d.o("user").s("login"), d.s("created_at"), d.s("updated_at"), (d.o("mergeable") as? JsonPrimitive)?.booleanOrNull, d.o("head").s("ref"),
        d.o("head").s("sha"), d.o("head").o("repo").s("full_name"), d.s("merge_base").ifEmpty { d.o("base").s("sha") }, d.b("merged"))

    override fun me(): String { login = req("GET", "/user").s("login"); return login }
    override fun orgs() = (try { paged("/orgs") } catch (e: ForgeError) { paged("/user/orgs") }).map { it.s("username") }
    override fun repos() = paged("/repos/search?sort=alpha&order=asc").map(::repo)
    override fun repo(full: String) = repo(req("GET", "/repos/$full")!!)
    override fun createRepo(name: String, description: String, org: String?) =
        repo(req("POST", if (org != null) "/orgs/${enc(org)}/repos" else "/user/repos") {
            put("name", name); put("description", description); put("default_branch", "main"); put("auto_init", true); put("readme", "Default")
        }!!)
    override fun fork(full: String) = repo(req("POST", "/repos/$full/forks") {}!!)
    override fun tree(full: String, ref: String): List<TreeFile> {
        val out = mutableListOf<TreeFile>(); var page = 1
        while (true) {
            val d = orIf<JsonElement?>(setOf(400, 404, 409), null) { req("GET", "/repos/$full/git/trees/${enc(ref)}?recursive=true&per_page=10000&page=$page") }
            val t = d.o("tree").list()
            out += t.filter { it.s("type") == "blob" }.map { TreeFile(it.s("path"), it.n("size"), it.s("sha")) }
            if (!d.b("truncated") || t.isEmpty()) return out
            page++
        }
    }
    override fun blob(full: String, sha: String): ByteArray = Base64.getMimeDecoder().decode(req("GET", "/repos/$full/git/blobs/$sha").s("content"))
    override fun download(full: String, path: String, ref: String, to: File) =
        save(call("GET", "$api/repos/$full/media/${encPath(path)}?ref=${enc(ref)}"), to)
    override fun canPush(full: String, branch: String) =
        orIf(setOf(404), true) { req("GET", "/repos/$full/branches/${encPath(branch)}").b("user_can_push") }
    override fun canApprove(full: String): Boolean {
        if (approverTeam.isNotEmpty())
            return paged("/user/teams").any { it.s("name") == approverTeam && it.o("organization").s("username") == full.substringBefore('/') }
        return req("GET", "/repos/$full").o("permissions").let { it.b("admin") || it.b("push") }
    }
    override fun reposWithPulls() = paged("/repos/issues/search?type=pulls&state=open").map { it.o("repository").s("full_name") }.toSet()
    override fun pulls(full: String) = paged("/repos/$full/pulls?state=open").map { pull(it) }
    override fun pull(full: String, n: Int) = pull(req("GET", "/repos/$full/pulls/$n"))
    override fun pullFiles(full: String, n: Int) = paged("/repos/$full/pulls/$n/files").map { PullFile(it.s("filename"), it.s("status"), it.s("previous_filename").ifEmpty { it.s("filename") }) }
    override fun reviews(full: String, n: Int) = paged("/repos/$full/pulls/$n/reviews").map { Review(it.s("state"), it.s("body"), it.o("user").s("login"), it.s("commit_id"), it.b("dismissed")) }
    override fun review(full: String, n: Int, approve: Boolean, body: String) { req("POST", "/repos/$full/pulls/$n/reviews") { put("event", if (approve) "APPROVED" else "REQUEST_CHANGES"); put("body", body) } }
    override fun merge(full: String, n: Int, title: String, message: String, force: Boolean) {
        req("POST", "/repos/$full/pulls/$n/merge") { put("Do", "merge"); put("MergeTitleField", title); put("MergeMessageField", message); if (force) put("force_merge", true) }
    }
    override fun comment(full: String, n: Int, body: String) { req("POST", "/repos/$full/issues/$n/comments") { put("body", body) } }
    override fun closePull(full: String, n: Int) { req("PATCH", "/repos/$full/pulls/$n") { put("state", "closed") } }
    override fun editPull(full: String, n: Int, body: String) { req("PATCH", "/repos/$full/pulls/$n") { put("body", body) } }
    override fun createPull(full: String, head: String, base: String, title: String, body: String) =
        pull(req("POST", "/repos/$full/pulls") { put("base", base); put("head", head); put("title", title); put("body", body) })
    override fun offerFork(fork: Repo, title: String, body: String) =
        createPull(fork.parent!!, "${fork.owner}:${fork.branch}", repo(fork.parent).branch, title, body).url

    /** The server puts files matching .gitattributes into large-file storage itself and checks every base version. */
    override fun commit(full: String, branch: String, from: String?, message: String, changes: List<Change>) {
        val parts = mutableListOf<Any>("{" + (if (from != null) "\"branch\":${q(from)},\"new_branch\":${q(branch)}" else "\"branch\":${q(branch)}") +
            ",\"message\":${q(message)},\"files\":[")
        changes.forEachIndexed { i, c ->
            val op = if (c.file == null) "delete" else if (c.baseSha == null) "create" else "update"
            parts += (if (i > 0) "," else "") + "{\"operation\":\"$op\",\"path\":${q(c.path)}" + (c.baseSha?.let { ",\"sha\":${q(it)}" } ?: "")
            if (c.file != null) { parts += ",\"content\":\""; parts += c.file; parts += "\"" }
            parts += "}"
        }
        parts += "]}"
        req("POST", "/repos/$full/contents", StreamedJson(parts))
    }
    override fun history(full: String, ref: String, path: String?) =
        orIf(setOf(404, 409), emptyList()) { req("GET", "/repos/$full/commits?sha=${enc(ref)}&limit=50&stat=false&files=false&verification=false" + (path?.let { "&path=${enc(it)}" } ?: "")).list() }
            .map { Commit(it.s("sha"), it.o("commit").s("message"), it.o("commit").o("author").s("name"), it.o("commit").o("author").s("date")) }
    override fun deleteBranch(full: String, branch: String) { req("DELETE", "/repos/$full/branches/${encPath(branch)}") }
}
