package cadgit.app

import android.annotation.SuppressLint
import android.content.Context
import android.opengl.GLES20
import android.opengl.GLSurfaceView
import android.opengl.Matrix
import android.view.MotionEvent
import android.view.ScaleGestureDetector
import org.xmlpull.v1.XmlPullParser
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.nio.channels.FileChannel
import java.util.zip.ZipFile
import javax.microedition.khronos.egl.EGLConfig
import javax.microedition.khronos.opengles.GL10
import kotlin.math.max
import kotlin.math.sqrt

/** Triangles ready to draw: x,y,z and the face normal for every corner, centred and scaled to fit. */
class Mesh(val data: FloatBuffer, val corners: Int)

object MeshReader {
    private const val MAX = 4_000_000   // triangles
    private class Floats(n: Int = 1 shl 16) { var a = FloatArray(n); var n = 0; fun add(v: Float) { if (n == a.size) a = a.copyOf(n * 2); a[n++] = v } }
    fun read(f: File): Mesh = build(when (f.extension.lowercase()) { "stl" -> stl(f); "3mf" -> tmf(f); else -> error("No preview for .${f.extension}") })

    private fun stl(f: File): Floats {
        val out = Floats()
        RandomAccessFile(f, "r").use { r ->
            val b = r.channel.map(FileChannel.MapMode.READ_ONLY, 0, r.length()).order(ByteOrder.LITTLE_ENDIAN)
            val n = if (r.length() >= 84) b.getInt(80) else -1
            if (n >= 0 && 84L + n * 50L == r.length()) {
                check(n <= MAX) { "This file is too big to preview here." }
                out.a = FloatArray(n * 9)
                for (i in 0 until n) for (k in 0 until 9) out.add(b.getFloat(84 + i * 50 + 12 + k * 4))
                return out
            }
        }
        f.forEachLine { l -> val t = l.trim(); if (t.startsWith("vertex", true)) t.split(Regex("\\s+")).drop(1).take(3).forEach { out.add(it.toFloat()) } }
        return out
    }

    private class Obj(val v: Floats = Floats(1024), val t: Floats = Floats(1024), val parts: MutableList<Pair<String, FloatArray?>> = mutableListOf())
    private fun matrix(s: String?): FloatArray? = s?.trim()?.split(Regex("\\s+"))?.map { it.toFloat() }?.takeIf { it.size == 12 }?.toFloatArray()
    private fun tmf(f: File): Floats = ZipFile(f).use { z ->
        val objs = HashMap<String, Obj>(); val items = mutableListOf<Pair<String, FloatArray?>>()
        val models = z.entries().asSequence().filter { it.name.endsWith(".model", true) }.toList()
        val main = models.firstOrNull { it.name.trimStart('/').equals("3D/3dmodel.model", true) } ?: models.firstOrNull() ?: error("No model in this 3MF file.")
        for (m in models) {
            val own = "/" + m.name.trimStart('/'); var cur: Obj? = null
            val p = android.util.Xml.newPullParser().apply { setInput(z.getInputStream(m), null) }
            fun at(n: String): String? = (0 until p.attributeCount).firstOrNull { p.getAttributeName(it).substringAfter(':') == n }?.let { p.getAttributeValue(it) }
            while (p.next() != XmlPullParser.END_DOCUMENT) if (p.eventType == XmlPullParser.START_TAG) when (p.name.substringAfter(':')) {
                "object" -> cur = Obj().also { objs[own + "#" + at("id")] = it }
                "vertex" -> cur?.v?.run { add(at("x")!!.toFloat()); add(at("y")!!.toFloat()); add(at("z")!!.toFloat()) }
                "triangle" -> cur?.t?.run { add(at("v1")!!.toFloat()); add(at("v2")!!.toFloat()); add(at("v3")!!.toFloat()) }
                "component" -> cur?.parts?.add((at("path") ?: own) + "#" + at("objectid") to matrix(at("transform")))
                "item" -> if (m === main) items += (at("path") ?: own) + "#" + at("objectid") to matrix(at("transform"))
            }
        }
        val out = Floats()
        fun put(id: String, ms: List<FloatArray>, depth: Int) {
            val o = objs[id] ?: return; if (depth > 16) return
            check(out.n / 9 + o.t.n / 3 <= MAX) { "This file is too big to preview here." }
            for (i in 0 until o.t.n) {
                val k = o.t.a[i].toInt() * 3; var x = o.v.a[k]; var y = o.v.a[k + 1]; var w = o.v.a[k + 2]
                for (m in ms) { val a = x * m[0] + y * m[3] + w * m[6] + m[9]; val b = x * m[1] + y * m[4] + w * m[7] + m[10]; val c = x * m[2] + y * m[5] + w * m[8] + m[11]; x = a; y = b; w = c }
                out.add(x); out.add(y); out.add(w)
            }
            o.parts.forEach { (c, m) -> put(c, (if (m != null) listOf(m) else emptyList()) + ms, depth + 1) }
        }
        (items.ifEmpty { objs.keys.map { it to null } }).forEach { (id, m) -> put(id, listOfNotNull(m), 0) }
        out
    }

    private fun build(f: Floats): Mesh {
        val n = f.n / 9 * 9; check(n > 0) { "There are no surfaces to show in this file." }
        val lo = FloatArray(3) { Float.MAX_VALUE }; val hi = FloatArray(3) { -Float.MAX_VALUE }; val a = f.a
        for (i in 0 until n) { val k = i % 3; if (a[i] < lo[k]) lo[k] = a[i]; if (a[i] > hi[k]) hi[k] = a[i] }
        val c = FloatArray(3) { (lo[it] + hi[it]) / 2 }
        val s = 2f / max(1e-6f, sqrt((0..2).sumOf { ((hi[it] - lo[it]) * (hi[it] - lo[it])).toDouble() }).toFloat())
        val b = ByteBuffer.allocateDirect(n * 8).order(ByteOrder.nativeOrder()).asFloatBuffer()
        for (i in 0 until n step 9) {
            val ux = a[i + 3] - a[i]; val uy = a[i + 4] - a[i + 1]; val uz = a[i + 5] - a[i + 2]; val vx = a[i + 6] - a[i]; val vy = a[i + 7] - a[i + 1]; val vz = a[i + 8] - a[i + 2]
            var x = uy * vz - uz * vy; var y = uz * vx - ux * vz; var z = ux * vy - uy * vx; val l = max(1e-20f, sqrt(x * x + y * y + z * z)); x /= l; y /= l; z /= l
            for (k in 0..2) { for (d in 0..2) b.put((a[i + k * 3 + d] - c[d]) * s); b.put(x); b.put(y); b.put(z) }
        }
        b.rewind(); return Mesh(b, n / 3)
    }
}

/** Drag to turn, pinch to zoom. */
@SuppressLint("ViewConstructor")
class MeshView(ctx: Context, private val mesh: Mesh, private val color: FloatArray, private val back: FloatArray) : GLSurfaceView(ctx), GLSurfaceView.Renderer {
    @Volatile private var yaw = -35f; @Volatile private var pitch = -60f; @Volatile private var zoom = 1f
    private var lx = 0f; private var ly = 0f; private var prog = 0; private var vbo = 0; private val proj = FloatArray(16)
    private val pinch = ScaleGestureDetector(ctx, object : ScaleGestureDetector.SimpleOnScaleGestureListener() {
        override fun onScale(d: ScaleGestureDetector): Boolean { zoom = (zoom * d.scaleFactor).coerceIn(.4f, 12f); requestRender(); return true }
    })
    init { setEGLContextClientVersion(2); setEGLConfigChooser(8, 8, 8, 8, 24, 0); setRenderer(this); renderMode = RENDERMODE_WHEN_DIRTY }
    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(e: MotionEvent): Boolean {
        parent?.requestDisallowInterceptTouchEvent(true); pinch.onTouchEvent(e)
        if (e.actionMasked == MotionEvent.ACTION_MOVE && e.pointerCount == 1 && !pinch.isInProgress) { yaw += (e.x - lx) * .4f; pitch = (pitch + (e.y - ly) * .4f).coerceIn(-180f, 0f); requestRender() }
        lx = e.x; ly = e.y; return true
    }
    override fun onSurfaceCreated(g: GL10?, c: EGLConfig?) {
        fun sh(t: Int, s: String) = GLES20.glCreateShader(t).also { GLES20.glShaderSource(it, s); GLES20.glCompileShader(it) }
        prog = GLES20.glCreateProgram()
        GLES20.glAttachShader(prog, sh(GLES20.GL_VERTEX_SHADER, "uniform mat4 m;uniform mat4 v;attribute vec3 p;attribute vec3 n;varying vec3 w;void main(){w=(v*vec4(n,0.)).xyz;gl_Position=m*vec4(p,1.);}"))
        GLES20.glAttachShader(prog, sh(GLES20.GL_FRAGMENT_SHADER, "precision mediump float;uniform vec3 c;varying vec3 w;void main(){vec3 n=normalize(w);float d=abs(dot(n,normalize(vec3(.35,.5,.8))));gl_FragColor=vec4(c*(.35+.65*d),1.);}"))
        GLES20.glLinkProgram(prog); GLES20.glEnable(GLES20.GL_DEPTH_TEST)
        val b = IntArray(1); GLES20.glGenBuffers(1, b, 0); vbo = b[0]; GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, vbo)
        mesh.data.rewind(); GLES20.glBufferData(GLES20.GL_ARRAY_BUFFER, mesh.corners * 24, mesh.data, GLES20.GL_STATIC_DRAW)
    }
    override fun onSurfaceChanged(g: GL10?, w: Int, h: Int) { GLES20.glViewport(0, 0, w, h); val a = w.toFloat() / h; val k = if (a < 1) 1 / a else 1f; Matrix.orthoM(proj, 0, -a * k * 1.05f, a * k * 1.05f, -k * 1.05f, k * 1.05f, -20f, 20f) }
    override fun onDrawFrame(g: GL10?) {
        GLES20.glClearColor(back[0], back[1], back[2], 1f); GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT or GLES20.GL_DEPTH_BUFFER_BIT)
        val r = FloatArray(16); Matrix.setIdentityM(r, 0); Matrix.rotateM(r, 0, pitch, 1f, 0f, 0f); Matrix.rotateM(r, 0, yaw, 0f, 0f, 1f)
        val s = r.copyOf(); Matrix.scaleM(s, 0, zoom, zoom, zoom); val m = FloatArray(16); Matrix.multiplyMM(m, 0, proj, 0, s, 0)
        GLES20.glUseProgram(prog); GLES20.glUniformMatrix4fv(GLES20.glGetUniformLocation(prog, "m"), 1, false, m, 0); GLES20.glUniformMatrix4fv(GLES20.glGetUniformLocation(prog, "v"), 1, false, r, 0)
        GLES20.glUniform3fv(GLES20.glGetUniformLocation(prog, "c"), 1, color, 0); GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, vbo)
        for ((name, off) in listOf("p" to 0, "n" to 12)) { val l = GLES20.glGetAttribLocation(prog, name); GLES20.glEnableVertexAttribArray(l); GLES20.glVertexAttribPointer(l, 3, GLES20.GL_FLOAT, false, 24, off) }
        GLES20.glDrawArrays(GLES20.GL_TRIANGLES, 0, mesh.corners)
    }
}
