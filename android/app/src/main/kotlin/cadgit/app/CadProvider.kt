package cadgit.app

import android.database.Cursor
import android.database.MatrixCursor
import android.os.CancellationSignal
import android.os.Handler
import android.os.HandlerThread
import android.os.ParcelFileDescriptor
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import android.provider.DocumentsContract.Root
import android.provider.DocumentsProvider
import android.webkit.MimeTypeMap
import cadgit.Library
import cadgit.Rules
import java.io.File
import java.io.FileNotFoundException

/**
 * "CAD Library" in other apps' Open and Save screens. Ids: "root", "o:<group>", "d:<project>|<folder>", "f:<project>|<file>".
 * Saving over a file keeps its name, so an export becomes the next version of it.
 */
class CadProvider : DocumentsProvider() {
    private val app get() = context!!.applicationContext as App
    private val lib: Library get() = app.library ?: throw FileNotFoundException("Sign in to ${BuildConfig.APP_NAME} first")
    private val closer by lazy { Handler(HandlerThread("cad-save").apply { start() }.looper) }
    override fun onCreate() = true

    override fun queryRoots(projection: Array<String>?): Cursor {
        val c = MatrixCursor(projection ?: arrayOf(Root.COLUMN_ROOT_ID, Root.COLUMN_DOCUMENT_ID, Root.COLUMN_TITLE, Root.COLUMN_SUMMARY, Root.COLUMN_FLAGS, Root.COLUMN_ICON, Root.COLUMN_MIME_TYPES))
        val a = app.account() ?: return c
        c.newRow().add(Root.COLUMN_ROOT_ID, "library").add(Root.COLUMN_DOCUMENT_ID, "root").add(Root.COLUMN_TITLE, BuildConfig.LIBRARY_NAME)
            .add(Root.COLUMN_SUMMARY, a.server.substringAfter("://").ifEmpty { a.kind }).add(Root.COLUMN_FLAGS, Root.FLAG_SUPPORTS_CREATE or Root.FLAG_SUPPORTS_IS_CHILD)
            .add(Root.COLUMN_ICON, R.mipmap.ic_launcher).add(Root.COLUMN_MIME_TYPES, "*/*")
        return c
    }

    private fun docs(p: Array<String>?) = MatrixCursor(p ?: arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE, Document.COLUMN_FLAGS, Document.COLUMN_SIZE, Document.COLUMN_LAST_MODIFIED, Document.COLUMN_SUMMARY))
    private fun split(id: String) = id.substring(2).split('|', limit = 2).let { it[0] to it.getOrElse(1) { "" } }
    private fun MatrixCursor.dir(id: String, name: String, write: Boolean, summary: String? = null) {
        newRow().add(Document.COLUMN_DOCUMENT_ID, id).add(Document.COLUMN_DISPLAY_NAME, name).add(Document.COLUMN_MIME_TYPE, Document.MIME_TYPE_DIR)
            .add(Document.COLUMN_FLAGS, if (write) Document.FLAG_DIR_SUPPORTS_CREATE else 0).add(Document.COLUMN_SUMMARY, summary)
    }
    private fun MatrixCursor.file(full: String, path: String) {
        val f = lib.file(full, path)
        newRow().add(Document.COLUMN_DOCUMENT_ID, "f:$full|$path").add(Document.COLUMN_DISPLAY_NAME, Rules.name(path)).add(Document.COLUMN_MIME_TYPE, listed(path))
            .add(Document.COLUMN_FLAGS, if (Rules.isReference(path)) 0 else Document.FLAG_SUPPORTS_WRITE)
            .add(Document.COLUMN_SIZE, if (f.exists()) f.length() else null).add(Document.COLUMN_LAST_MODIFIED, if (f.exists()) f.lastModified() else null)
            .add(Document.COLUMN_SUMMARY, if (f.exists()) null else "On the server")
    }
    private fun opened() = app.pref("opened")?.split('|', limit = 2)?.takeIf { it.size == 2 && lib.repos.any { r -> r.fullName == it[0] } }

    override fun queryDocument(id: String, projection: Array<String>?): Cursor = docs(projection).apply {
        when {
            id == "root" -> dir(id, BuildConfig.LIBRARY_NAME, false)
            id.startsWith("o:") -> dir(id, id.substring(2), false)
            id.startsWith("d:") -> split(id).let { (full, p) -> dir(id, Rules.name(p).ifEmpty { full.substringAfterLast('/') }, !Rules.isReference(p)) }
            else -> split(id).let { (full, p) -> file(full, p) }
        }
    }

    override fun queryChildDocuments(parent: String, projection: Array<String>?, sortOrder: String?): Cursor = docs(projection).apply {
        when {
            parent == "root" -> {
                opened()?.let { (full, p) -> val f = Rules.folder(p); dir("d:$full|$f", "★ ${full.substringAfterLast('/')}" + if (f.isEmpty()) "" else " / $f", true, "The project you opened last") }
                lib.repos.map { it.owner }.distinct().forEach { dir("o:$it", it, false) }
            }
            parent.startsWith("o:") -> lib.repos.filter { it.owner == parent.substring(2) }.forEach { dir("d:${it.fullName}|", it.name, true, it.description) }
            else -> {
                val (full, folder) = split(parent)
                if (lib.knownPaths(full).isEmpty()) runCatching { lib.rows(full) }   // never looked at: ask the server once
                val pre = if (folder.isEmpty()) "" else "$folder/"
                val inside = lib.knownPaths(full).filter { it.startsWith(pre) && !it.startsWith(".git") }.map { it.removePrefix(pre) }
                inside.filter { '/' in it }.map { it.substringBefore('/') }.distinct().forEach { dir("d:$full|$pre$it", it, !Rules.isReference("$pre$it")) }
                inside.filter { '/' !in it }.forEach { file(full, pre + it) }
            }
        }
        setNotificationUri(context!!.contentResolver, DocumentsContract.buildChildDocumentsUri("${context!!.packageName}.documents", parent))
    }

    override fun isChildDocument(parent: String, id: String): Boolean = when {
        parent == "root" -> true
        parent.startsWith("o:") -> id.length > 2 && split(id).first.startsWith(parent.substring(2) + "/")
        else -> split(parent).let { (f, p) -> id.length > 2 && split(id).let { (g, q) -> f == g && (p.isEmpty() || q.startsWith("$p/")) } }
    }

    override fun getDocumentType(id: String) = if (id.startsWith("f:")) listed(id) else Document.MIME_TYPE_DIR

    override fun openDocument(id: String, mode: String, signal: CancellationSignal?): ParcelFileDescriptor {
        val (full, path) = split(id); val f = lib.file(full, path)
        if ('w' !in mode) {
            if (!f.exists()) try { lib.download(full, listOf(path)) } catch (e: Exception) { throw FileNotFoundException(e.message) }
            return ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY)
        }
        if (Rules.isReference(path)) throw FileNotFoundException("The originals in _reference can't be changed")
        // Written beside the file and swapped in when complete, so a stopped save never damages it.
        f.parentFile!!.mkdirs()
        val tmp = File(f.parentFile, "${f.name}.${System.nanoTime()}${Library.PART}")
        if (('r' in mode || 'a' in mode) && f.exists()) f.copyTo(tmp)
        return ParcelFileDescriptor.open(tmp, ParcelFileDescriptor.parseMode(mode) or ParcelFileDescriptor.MODE_CREATE, closer) { err ->
            if (err == null && tmp.length() > 0 && tmp.renameTo(f)) {
                changed(full, path)
                if (!Rules.isNative(path)) app.fileExported(FileRef(full, path))
            } else tmp.delete()
        }
    }
    private fun changed(full: String, path: String) = context!!.contentResolver.notifyChange(
        DocumentsContract.buildChildDocumentsUri("${context!!.packageName}.documents", "d:$full|${Rules.folder(path)}"), null)

    override fun createDocument(parent: String, mimeType: String, displayName: String): String {
        if (!parent.startsWith("d:")) throw FileNotFoundException("Open a project first, then save")
        val (full, folder) = split(parent); val name = displayName.trim().trimStart('.').replace(Regex("[/\\\\:*?\"<>|]"), "-")
        if (name.isEmpty()) throw FileNotFoundException("Give the file a name")
        val path = if (folder.isEmpty()) name else "$folder/$name"
        if (Rules.isReference(path)) throw FileNotFoundException("The originals in _reference can't be changed")
        if (mimeType == Document.MIME_TYPE_DIR) { lib.file(full, path).mkdirs(); return "d:$full|$path" }   // appears once it holds a file
        // A file of that name is already in the project: this is its next version.
        val same = lib.knownPaths(full).firstOrNull { it.equals(path, ignoreCase = true) } ?: path
        // Start from the server's copy, so the save knows which version this one replaces.
        if (same in lib.knownPaths(full) && !lib.file(full, same).exists()) try { lib.download(full, listOf(same)) } catch (e: Exception) { throw FileNotFoundException(e.message) }
        return "f:$full|$same"
    }

    companion object {
        private val MIMES = mapOf("step" to "model/step", "stp" to "model/step", "stl" to "model/stl", "3mf" to "model/3mf", "iges" to "model/iges", "igs" to "model/iges",
            "sc" to "application/x-solidcraft", "solidcraft" to "application/x-solidcraft", "svg" to "image/svg+xml", "dxf" to "image/vnd.dxf", "dwg" to "image/vnd.dwg", "md" to "text/markdown")
        fun mime(path: String) = Rules.ext(path).let { MIMES[it] ?: MimeTypeMap.getSingleton().getMimeTypeFromExtension(it) ?: "application/octet-stream" }
        /** In file screens CAD files are "any file": CAD apps save with that type, and Android greys out files of any other. */
        fun listed(path: String) = if (Rules.ext(path) in Rules.CAD) "application/octet-stream" else mime(path)
        /** What SolidCraft for Android reads. */
        val SOLIDCRAFT = setOf("sc", "solidcraft", "step", "stp", "igs", "iges", "3mf", "stl", "obj", "gltf", "glb", "fcstd", "3dm")
    }
}
