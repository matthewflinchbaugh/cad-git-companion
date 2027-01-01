package cadgit

/** The same rules as the desktop app (companion/cadgit/config.py): keep the two in step. */
object Rules {
    val MASTER = setOf("step", "stp")
    val NATIVE = setOf("sc", "solidcraft", "f3d", "f3z")
    val LOCKABLE = listOf("sc", "solidcraft", "step", "stp", "f3d", "f3z", "stl", "3mf", "iges", "igs", "dxf", "dwg")
    val CAD = (LOCKABLE + "svg").toSet()
    const val REFERENCE = "_reference"

    fun ext(path: String): String = path.substringAfterLast('/').let { if ('.' in it) it.substringAfterLast('.').lowercase() else "" }
    fun name(path: String) = path.substringAfterLast('/')
    fun folder(path: String) = path.substringBeforeLast('/', "")
    fun stem(path: String) = name(path).let { if (it.lastIndexOf('.') > 0) it.substringBeforeLast('.') else it }
    fun isNative(path: String) = ext(path) in NATIVE
    fun isReference(path: String) = path.substringBefore('/') == REFERENCE
    fun isLockable(path: String) = ext(path) in LOCKABLE

    /** A project name the server accepts. */
    fun slug(name: String): String =
        name.trim().lowercase().replace(Regex("[^a-z0-9._-]+"), "-").trim('-', '.').ifEmpty { "project" }

    /** Every file of one design: same name and folder in any CAD format, plus its _reference original. */
    fun designSet(tree: Collection<String>, path: String): List<String> {
        val home = folder(if (isReference(path)) path.substringAfter('/') else path)
        val ref = if (home.isEmpty()) REFERENCE else "$REFERENCE/$home"
        val stem = stem(path).lowercase()
        return (tree.filter { isLockable(it) && stem(it).lowercase() == stem && (folder(it) == home || folder(it) == ref) } + path)
            .distinct().sorted()
    }

    private fun ci(ext: String) = "*." + ext.map { if (it.isLetter()) "[${it.lowercase()}${it.uppercase()}]" else "$it" }.joinToString("")
    val GITATTRIBUTES = (LOCKABLE.map { "${ci(it)} filter=lfs diff=lfs merge=lfs -text lockable" } +
        listOf("pdf", "png", "jpg").map { "${ci(it)} filter=lfs diff=lfs merge=lfs -text" } +
        "${ci("svg")} text lockable").joinToString("\n") + "\n"
    val GITIGNORE = "# STEP is the master copy everyone edits. SolidCraft and Fusion files stay on your own computer;\n" +
        "# the original native files are kept read-only in _reference/.\n" +
        listOf("f3d", "f3z", "sc", "solidcraft").joinToString("\n") { ci(it) } + "\n!/$REFERENCE/**\n"

    /** Whether .gitattributes sends this path to large-file storage (the last matching line wins). */
    fun isLfs(attributes: String, path: String): Boolean {
        var lfs = false
        for (line in attributes.lines().map { it.trim() }) {
            if (line.isEmpty() || line.startsWith("#")) continue
            val parts = line.split(Regex("\\s+"))
            if (!glob(parts[0]).matches(if ('/' in parts[0]) path else name(path))) continue
            for (a in parts.drop(1)) if (a == "filter=lfs") lfs = true else if (a.startsWith("filter=") || a == "-filter" || a == "!filter") lfs = false
        }
        return lfs
    }

    private fun glob(pattern: String): Regex {
        val p = pattern.removePrefix("/"); val sb = StringBuilder(); var i = 0
        while (i < p.length) {
            when (val c = p[i]) {
                '*' -> if (p.startsWith("**/", i)) { sb.append("(?:.*/)?"); i += 2 } else if (p.startsWith("**", i)) { sb.append(".*"); i++ } else sb.append("[^/]*")
                '?' -> sb.append("[^/]")
                '[' -> { val end = p.indexOf(']', i + 1); if (end < 0) sb.append("\\[") else { sb.append(p.substring(i, end + 1).replace("[!", "[^")); i = end } }
                else -> sb.append(Regex.escape(c.toString()))
            }
            i++
        }
        return Regex(sb.toString())
    }

    /** "v1.10.0" is newer than "1.9.3". */
    fun newer(a: String, b: String): Boolean {
        fun v(s: String) = Regex("\\d+").findAll(s.substringBefore('-')).map { it.value.toInt() }.toList()
        val x = v(a); val y = v(b)
        for (i in 0 until maxOf(x.size, y.size)) { val d = (x.getOrElse(i) { 0 }) - (y.getOrElse(i) { 0 }); if (d != 0) return d > 0 }
        return false
    }
}
