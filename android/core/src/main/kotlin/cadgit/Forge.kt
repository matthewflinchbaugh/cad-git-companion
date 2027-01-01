package cadgit

import kotlinx.serialization.json.*
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import java.io.File
import java.io.FilterOutputStream
import java.io.IOException
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.TimeUnit

class ForgeError(message: String, val status: Int = 0) : Exception(message)

data class Repo(val fullName: String, val owner: String, val name: String, val description: String, val fork: Boolean,
                val parent: String?, val cloneUrl: String, val htmlUrl: String, val updated: String, val branch: String)
data class TreeFile(val path: String, val size: Long, val sha: String)
data class Lock(val id: String, val path: String, val owner: String, val at: String)
data class Pull(val number: Int, val title: String, val body: String, val open: Boolean, val url: String, val author: String,
                val created: String, val updated: String, val mergeable: Boolean?, val headRef: String, val headSha: String,
                val headRepo: String, val base: String, val merged: Boolean = false)
data class Review(val state: String, val body: String, val user: String, val commit: String, val dismissed: Boolean)
data class PullFile(val path: String, val status: String, val old: String)
data class Commit(val sha: String, val message: String, val author: String, val date: String)
/** One file of a save. [file] null deletes it; [baseSha] is the version it started from (null: a new file). */
data class Change(val path: String, val file: File?, val baseSha: String?)
data class Release(val version: String, val apkUrl: String, val notes: String)

// --- small JSON helpers ---
internal fun JsonElement?.o(k: String): JsonElement? = (this as? JsonObject)?.get(k)?.takeIf { it !is JsonNull }
internal fun JsonElement?.s(k: String): String = (o(k) as? JsonPrimitive)?.contentOrNull ?: ""
internal fun JsonElement?.b(k: String): Boolean = (o(k) as? JsonPrimitive)?.booleanOrNull ?: false
internal fun JsonElement?.n(k: String): Long = (o(k) as? JsonPrimitive)?.longOrNull ?: 0
internal fun JsonElement?.list(): List<JsonElement> = (this as? JsonArray) ?: emptyList()
internal fun enc(s: String): String = URLEncoder.encode(s, "UTF-8").replace("+", "%20")
internal fun encPath(s: String): String = s.split('/').joinToString("/") { enc(it) }
internal fun q(s: String): String = JsonPrimitive(s).toString()
private val JSON = "application/json".toMediaType()
internal const val LFS_TYPE = "application/vnd.git-lfs+json"
internal const val POINTER = "version https://git-lfs.github.com/spec/v1"

fun sha256(f: File): String {
    val d = MessageDigest.getInstance("SHA-256"); val buf = ByteArray(1 shl 16)
    f.inputStream().use { while (true) { val n = it.read(buf); if (n < 0) break; d.update(buf, 0, n) } }
    return d.digest().joinToString("") { "%02x".format(it) }
}

/** One git platform. Calls block: run them off the main thread. */
abstract class Forge(server: String, protected val token: String) {
    val server = server.trim().trimEnd('/')
    var login = ""; protected set
    abstract val label: String
    protected abstract val api: String
    protected abstract fun auth(b: Request.Builder)
    /** Where a person makes an access token. */
    abstract val tokenPage: String

    // --- plumbing ---
    protected fun call(method: String, url: String, body: RequestBody? = null, headers: Map<String, String> = emptyMap(), withAuth: Boolean = true): Response {
        val b = try { Request.Builder().url(url) } catch (e: IllegalArgumentException) { throw ForgeError("That server address isn't valid: $server") }
        if (withAuth) auth(b)
        b.header("Accept", "application/json")
        headers.forEach { (k, v) -> b.header(k, v) }
        b.method(method, body ?: if (method in setOf("POST", "PUT", "PATCH")) ByteArray(0).toRequestBody() else null)
        val r = try { http.newCall(b.build()).execute() } catch (e: IOException) {
            throw ForgeError("Can't reach $server. Check the Wi-Fi or VPN. (${e.message ?: e.javaClass.simpleName})")
        }
        if (r.isSuccessful) return r
        val text = r.use { runCatching { it.body.string() }.getOrDefault("") }
        if (r.code == 401) throw ForgeError("The server refused the access token. Sign in again.", 401)
        val j = runCatching { Json.parseToJsonElement(text) }.getOrNull()
        val msg = j.s("message").ifEmpty { j.o("message")?.toString() ?: j.s("error").ifEmpty { text.take(200) } }
        throw ForgeError("$msg (${r.code})".trim(), r.code)
    }

    protected fun req(method: String, path: String, body: RequestBody? = null): JsonElement? =
        call(method, if (path.startsWith("http")) path else api + path, body).use { r -> r.body.string().let { if (it.isBlank()) null else Json.parseToJsonElement(it) } }
    protected fun req(method: String, path: String, body: JsonObjectBuilder.() -> Unit): JsonElement? =
        req(method, path, buildJsonObject(body).toString().toRequestBody(JSON))

    protected open val pageSize = 50
    protected open val pageParam = "limit"
    protected fun paged(path: String): List<JsonElement> {
        val out = mutableListOf<JsonElement>(); var page = 1
        while (true) {
            val r = req("GET", path + (if ('?' in path) "&" else "?") + "page=$page&$pageParam=$pageSize")
            val batch = (if (r is JsonObject) r.o("data") ?: r.o("items") else r).list()
            out += batch
            if (batch.size < pageSize) return out
            page++
        }
    }
    protected fun <T> orIf(codes: Set<Int>, other: T, f: () -> T): T = try { f() } catch (e: ForgeError) { if (e.status in codes) other else throw e }

    // --- what each platform provides ---
    abstract fun me(): String
    abstract fun orgs(): List<String>
    abstract fun repos(): List<Repo>
    abstract fun repo(full: String): Repo
    abstract fun createRepo(name: String, description: String, org: String?): Repo
    abstract fun fork(full: String): Repo
    abstract fun tree(full: String, ref: String): List<TreeFile>
    abstract fun blob(full: String, sha: String): ByteArray
    abstract fun download(full: String, path: String, ref: String, to: File)
    /** False when saves to the branch need approval. Throws when it can't tell. */
    abstract fun canPush(full: String, branch: String): Boolean
    abstract fun canApprove(full: String): Boolean
    abstract fun reposWithPulls(): Set<String>
    abstract fun pulls(full: String): List<Pull>
    abstract fun pull(full: String, n: Int): Pull
    abstract fun pullFiles(full: String, n: Int): List<PullFile>
    abstract fun reviews(full: String, n: Int): List<Review>
    abstract fun review(full: String, n: Int, approve: Boolean, body: String)
    abstract fun merge(full: String, n: Int, title: String, message: String, force: Boolean)
    abstract fun comment(full: String, n: Int, body: String)
    abstract fun closePull(full: String, n: Int)
    abstract fun editPull(full: String, n: Int, body: String)
    abstract fun createPull(full: String, head: String, base: String, title: String, body: String): Pull
    /** Offer a fork's main branch to its original. Returns the web address. */
    abstract fun offerFork(fork: Repo, title: String, body: String): String
    /** One commit with all [changes]; refuses when a file's base version isn't the newest. [from]: make [branch] from it first. */
    abstract fun commit(full: String, branch: String, from: String?, message: String, changes: List<Change>)
    abstract fun history(full: String, ref: String, path: String?): List<Commit>
    abstract fun deleteBranch(full: String, branch: String)

    // --- large files and locks: the Git LFS API, the same everywhere ---
    protected open fun lfsUser() = login.ifEmpty { "token" }
    private fun lfs(full: String) = "$server/$full.git/info/lfs"
    private fun lfsHeaders() = mapOf("Accept" to LFS_TYPE, "Authorization" to Credentials.basic(lfsUser(), token))
    private fun lfsPost(full: String, path: String, body: JsonObjectBuilder.() -> Unit): JsonElement? =
        call("POST", lfs(full) + path, buildJsonObject(body).toString().toByteArray().toRequestBody(LFS_TYPE.toMediaType()), lfsHeaders(), withAuth = false)
            .use { r -> r.body.string().let { if (it.isBlank()) null else Json.parseToJsonElement(it) } }

    fun locks(full: String): List<Lock> {
        val out = mutableListOf<Lock>(); var cursor = ""
        do {
            val j = orIf<JsonElement?>(setOf(404, 501), null) {
                call("GET", lfs(full) + "/locks?limit=100" + if (cursor.isEmpty()) "" else "&cursor=${enc(cursor)}", null, lfsHeaders(), withAuth = false)
                    .use { Json.parseToJsonElement(it.body.string()) }
            }
            val batch = j.o("locks").list()
            out += batch.map { Lock(it.s("id"), it.s("path"), it.o("owner").s("name"), it.s("locked_at")) }
            cursor = if (batch.isEmpty()) "" else j.s("next_cursor")
        } while (cursor.isNotEmpty())
        return out.distinctBy { it.id }
    }
    fun lock(full: String, path: String) { lfsPost(full, "/locks") { put("path", path) } }
    fun unlock(full: String, id: String, force: Boolean) { lfsPost(full, "/locks/$id/unlock") { put("force", force) } }

    protected fun lfsUpload(full: String, f: File): String {
        val oid = sha256(f); val size = f.length()
        val obj = lfsPost(full, "/objects/batch") {
            put("operation", "upload"); putJsonArray("transfers") { add("basic") }
            putJsonArray("objects") { addJsonObject { put("oid", oid); put("size", size) } }
        }.o("objects").list().firstOrNull()
        obj.o("error")?.let { throw ForgeError("Large file refused: ${it.s("message")}") }
        fun hdr(a: JsonElement) = (a.o("header") as? JsonObject)?.mapValues { (it.value as JsonPrimitive).content } ?: emptyMap()
        obj.o("actions").o("upload")?.let { call("PUT", it.s("href"), f.asRequestBody("application/octet-stream".toMediaType()), hdr(it), withAuth = false).close() }
        obj.o("actions").o("verify")?.let { a ->
            call("POST", a.s("href"), buildJsonObject { put("oid", oid); put("size", size) }.toString().toByteArray().toRequestBody(LFS_TYPE.toMediaType()),
                mapOf("Accept" to LFS_TYPE) + hdr(a), withAuth = false).close()
        }
        return "$POINTER\noid sha256:$oid\nsize $size\n"
    }
    protected fun lfsDownload(full: String, pointer: String, to: File) {
        val oid = Regex("oid sha256:([0-9a-f]{64})").find(pointer)?.groupValues?.get(1) ?: throw ForgeError("Unreadable large-file pointer")
        val size = Regex("size (\\d+)").find(pointer)?.groupValues?.get(1)?.toLong() ?: 0
        val obj = lfsPost(full, "/objects/batch") {
            put("operation", "download"); putJsonArray("transfers") { add("basic") }
            putJsonArray("objects") { addJsonObject { put("oid", oid); put("size", size) } }
        }.o("objects").list().firstOrNull()
        val a = obj.o("actions").o("download") ?: throw ForgeError("The large file isn't on the server: ${obj.o("error").s("message")}")
        save(call("GET", a.s("href"), null, (a.o("header") as? JsonObject)?.mapValues { (it.value as JsonPrimitive).content } ?: emptyMap(), withAuth = false), to)
        if (sha256(to) != oid) { to.delete(); throw ForgeError("The download was damaged. Try again.") }
    }
    protected fun save(r: Response, to: File) = try {
        r.use { to.outputStream().use { o -> it.body.byteStream().copyTo(o) } }; Unit
    } catch (e: IOException) { to.delete(); throw ForgeError("The download stopped: ${e.message}") }

    /** Fetch a file whose git blob may be a large-file pointer. */
    protected fun saveResolved(full: String, r: Response, to: File) {
        save(r, to)
        if (to.length() < 1024) { val t = to.readText(); if (t.startsWith(POINTER)) lfsDownload(full, t, to) }
    }
    protected fun attributes(full: String, tree: List<TreeFile>): String =
        tree.firstOrNull { it.path == ".gitattributes" }?.let { String(blob(full, it.sha)) } ?: ""
    protected fun checkBases(tree: List<TreeFile>, changes: List<Change>) {
        val now = tree.associate { it.path to it.sha }
        val bad = changes.filter { now[it.path] != it.baseSha }
        if (bad.isNotEmpty()) throw ForgeError("Someone saved a newer version just now: " + bad.joinToString { it.path }, 409)
    }

    /** JSON whose file contents are streamed as base64, so big files never sit in memory. */
    protected class StreamedJson(private val parts: List<Any>) : RequestBody() {
        override fun contentType() = JSON
        override fun writeTo(sink: BufferedSink) {
            for (p in parts) if (p is File) {
                val b64 = Base64.getEncoder().wrap(object : FilterOutputStream(sink.outputStream()) {
                    override fun write(b: ByteArray, off: Int, len: Int) = out.write(b, off, len)
                    override fun close() {}
                })
                b64.use { o -> p.inputStream().use { it.copyTo(o) } }
            } else sink.writeUtf8(p as String)
        }
    }

    companion object {
        val http: OkHttpClient = OkHttpClient.Builder().connectTimeout(12, TimeUnit.SECONDS).readTimeout(5, TimeUnit.MINUTES)
            .writeTimeout(5, TimeUnit.MINUTES).build()

        fun make(kind: String, server: String, token: String, approverTeam: String = ""): Forge = when (kind) {
            "github" -> GitHub(server, token)
            "gitlab" -> GitLab(server, token)
            else -> Gitea(server, token, approverTeam)
        }

        /** Newest release with an Android build, or null. */
        fun latest(kind: String, server: String, repo: String, token: String?): Release? {
            val url = if (kind == "github") "https://api.github.com/repos/$repo/releases/latest" else "${server.trimEnd('/')}/api/v1/repos/$repo/releases/latest"
            val b = Request.Builder().url(url.toHttpUrl()).header("Accept", "application/json")
            if (token != null) b.header("Authorization", "token $token")
            return http.newCall(b.build()).execute().use { r ->
                if (!r.isSuccessful) return null
                val j = Json.parseToJsonElement(r.body.string())
                val apk = j.o("assets").list().firstOrNull { it.s("name").endsWith("-android.apk") } ?: return null
                Release(j.s("tag_name").removePrefix("v"), apk.s("browser_download_url"), j.s("body"))
            }
        }
    }
}
