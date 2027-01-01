package cadgit

import kotlinx.serialization.json.*
import okhttp3.Request
import java.io.File

class GitLab(server: String, token: String) : Forge(server.ifBlank { "https://gitlab.com" }, token) {
    override val label = "GitLab"
    override val api = "${this.server}/api/v4"
    override val tokenPage = "${this.server}/-/user_settings/personal_access_tokens"
    override val pageSize = 100
    override val pageParam = "per_page"
    override fun auth(b: Request.Builder) { b.header("PRIVATE-TOKEN", token) }
    private var userId = 0L
    private val mark = Regex("\\[changes requested @([0-9a-f]*)]")
    private fun p(full: String) = "/projects/${enc(full)}"
    private fun mrs(full: String) = p(full) + "/merge_requests"

    private fun repo(d: JsonElement) = Repo(d.s("path_with_namespace"), d.o("namespace").s("full_path"), d.s("path"), d.s("description"),
        d.o("forked_from_project") != null, d.o("forked_from_project").s("path_with_namespace").ifEmpty { null }, d.s("http_url_to_repo"), d.s("web_url"),
        d.s("last_activity_at"), d.s("default_branch").ifEmpty { "main" })
    private fun mr(d: JsonElement?, full: String) = Pull(d.n("iid").toInt(), d.s("title"), d.s("description"), d.s("state") == "opened", d.s("web_url"),
        d.o("author").s("username"), d.s("created_at"), d.s("updated_at"), when (d.s("merge_status")) { "can_be_merged" -> true; "cannot_be_merged" -> false; else -> null },
        d.s("source_branch"), d.s("sha"), if (d.n("source_project_id") == d.n("target_project_id")) full else "", d.o("diff_refs").s("base_sha"), d.s("state") == "merged")

    override fun me(): String { val d = req("GET", "/user"); login = d.s("username"); userId = d.n("id"); return login }
    override fun orgs() = paged("/groups?min_access_level=10").map { it.s("full_path") }
    override fun repos() = paged("/projects?membership=true&order_by=path&sort=asc").map(::repo)
    override fun repo(full: String) = repo(req("GET", p(full))!!)
    override fun createRepo(name: String, description: String, org: String?): Repo {
        val ns = org?.let { req("GET", "/namespaces/${enc(it)}").n("id") }
        return repo(req("POST", "/projects") { put("name", name); put("path", name); put("description", description); put("initialize_with_readme", true); put("default_branch", "main"); ns?.let { put("namespace_id", it) } }!!)
    }
    override fun fork(full: String) = repo(req("POST", p(full) + "/fork") {}!!)
    override fun tree(full: String, ref: String) =
        orIf(setOf(404), emptyList()) { paged(p(full) + "/repository/tree?recursive=true&ref=${enc(ref)}") }.filter { it.s("type") == "blob" }.map { TreeFile(it.s("path"), 0, it.s("id")) }
    override fun blob(full: String, sha: String): ByteArray = call("GET", api + p(full) + "/repository/blobs/$sha/raw").use { it.body.bytes() }
    override fun download(full: String, path: String, ref: String, to: File) =
        saveResolved(full, call("GET", api + p(full) + "/repository/files/${enc(path)}/raw?ref=${enc(ref)}&lfs=true"), to)
    private fun access(full: String): Long = req("GET", p(full)).o("permissions").let { maxOf(it.o("project_access").n("access_level"), it.o("group_access").n("access_level")) }
    override fun canPush(full: String, branch: String): Boolean {
        val level = access(full)
        val prot = orIf<JsonElement?>(setOf(404), null) { req("GET", p(full) + "/protected_branches/${enc(branch)}") } ?: return true
        if (level < 30) return false
        val levels = prot.o("push_access_levels").list()
        return levels.any { it.n("user_id") == userId && userId != 0L } || levels.any { it.n("access_level") in 1..level }
    }
    override fun canApprove(full: String) = access(full) >= 40
    override fun reposWithPulls() = paged("/merge_requests?scope=all&state=opened").map { it.o("references").s("full").substringBeforeLast('!') }.toSet()
    override fun pulls(full: String) = paged(mrs(full) + "?state=opened").map { mr(it, full) }
    override fun pull(full: String, n: Int) = mr(req("GET", "${mrs(full)}/$n"), full)
    override fun pullFiles(full: String, n: Int) = paged("${mrs(full)}/$n/diffs").map {
        PullFile(it.s("new_path"), if (it.b("new_file")) "added" else if (it.b("deleted_file")) "deleted" else if (it.b("renamed_file")) "renamed" else "modified", it.s("old_path"))
    }
    override fun reviews(full: String, n: Int): List<Review> =
        orIf<JsonElement?>(setOf(403, 404), null) { req("GET", "${mrs(full)}/$n/approvals") }.o("approved_by").list().map { Review("APPROVED", "", it.o("user").s("username"), "", false) } +
            paged("${mrs(full)}/$n/notes?sort=asc").filter { !it.b("system") && !it.b("resolved") }.mapNotNull { note ->
                mark.find(note.s("body"))?.let { Review("REQUEST_CHANGES", note.s("body").replace(mark, "").trim(), note.o("author").s("username"), it.groupValues[1], false) }
            }
    override fun review(full: String, n: Int, approve: Boolean, body: String) {
        if (approve) { orIf<JsonElement?>(setOf(403, 404), null) { req("POST", "${mrs(full)}/$n/approve") }; if (body.isNotBlank()) comment(full, n, body) }
        else comment(full, n, "$body\n\n[changes requested @${pull(full, n).headSha}]")
    }
    override fun merge(full: String, n: Int, title: String, message: String, force: Boolean) { req("PUT", "${mrs(full)}/$n/merge") { put("merge_commit_message", "$title\n\n$message".trim()) } }
    override fun comment(full: String, n: Int, body: String) { req("POST", "${mrs(full)}/$n/notes") { put("body", body) } }
    override fun closePull(full: String, n: Int) { req("PUT", "${mrs(full)}/$n") { put("state_event", "close") } }
    override fun editPull(full: String, n: Int, body: String) { req("PUT", "${mrs(full)}/$n") { put("description", body) } }
    override fun createPull(full: String, head: String, base: String, title: String, body: String) =
        mr(req("POST", mrs(full)) { put("source_branch", head); put("target_branch", base); put("title", title); put("description", body) }, full)
    override fun offerFork(fork: Repo, title: String, body: String): String {
        val target = req("GET", p(fork.parent!!))
        return req("POST", mrs(fork.fullName)) { put("source_branch", fork.branch); put("target_branch", target.s("default_branch")); put("target_project_id", target.n("id")); put("title", title); put("description", body) }.s("web_url")
    }
    override fun commit(full: String, branch: String, from: String?, message: String, changes: List<Change>) {
        val ref = from ?: branch
        val tree = tree(full, ref)
        checkBases(tree, changes)
        val attrs = attributes(full, tree)
        val parts = mutableListOf<Any>("{\"branch\":${q(branch)}" + (if (from != null) ",\"start_branch\":${q(from)}" else "") + ",\"commit_message\":${q(message)},\"actions\":[")
        changes.forEachIndexed { i, c ->
            val last = c.baseSha?.let { call("HEAD", api + p(full) + "/repository/files/${enc(c.path)}?ref=${enc(ref)}").use { r -> r.header("X-Gitlab-Last-Commit-Id") } }
            val action = if (c.file == null) "delete" else if (c.baseSha == null) "create" else "update"
            parts += (if (i > 0) "," else "") + "{\"action\":\"$action\",\"file_path\":${q(c.path)}" + (last?.let { ",\"last_commit_id\":${q(it)}" } ?: "")
            if (c.file != null) {
                if (Rules.isLfs(attrs, c.path)) parts += ",\"content\":${q(lfsUpload(full, c.file))}"
                else { parts += ",\"encoding\":\"base64\",\"content\":\""; parts += c.file; parts += "\"" }
            }
            parts += "}"
        }
        parts += "]}"
        req("POST", p(full) + "/repository/commits", StreamedJson(parts))
    }
    override fun history(full: String, ref: String, path: String?) =
        orIf(setOf(404), emptyList()) { req("GET", p(full) + "/repository/commits?ref_name=${enc(ref)}&per_page=50" + (path?.let { "&path=${enc(it)}" } ?: "")).list() }
            .map { Commit(it.s("id"), it.s("message"), it.s("author_name"), it.s("committed_date")) }
    override fun deleteBranch(full: String, branch: String) { req("DELETE", p(full) + "/repository/branches/${enc(branch)}") }
    override fun lfsUser() = login.ifEmpty { "oauth2" }
}
