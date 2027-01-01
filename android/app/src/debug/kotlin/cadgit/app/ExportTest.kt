package cadgit.app

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import java.io.File

/** Test builds only: export a file the way SolidCraft for Android does (create document, then write once with mode "w"). */
class ExportTest : Activity() {
    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        if (b == null) startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("application/octet-stream").putExtra(Intent.EXTRA_TITLE, intent.getStringExtra("name") ?: "Untitled.step"), 1)
    }
    @Deprecated("") override fun onActivityResult(q: Int, r: Int, d: Intent?) {
        d?.data?.let { u -> contentResolver.openOutputStream(u, "w")!!.use { it.write(File(filesDir, "test-export").readBytes()) } }
        finish()
    }
}
