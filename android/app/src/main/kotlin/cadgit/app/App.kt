package cadgit.app

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.core.app.NotificationCompat
import androidx.core.content.edit
import cadgit.Forge
import cadgit.Library
import kotlinx.coroutines.flow.MutableStateFlow
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class Account(val kind: String, val server: String, val login: String)
data class FileRef(val repo: String, val path: String)

class App : Application() {
    val prefs by lazy { getSharedPreferences("settings", Context.MODE_PRIVATE) }
    @Volatile var library: Library? = null; private set
    /** A file another app just saved into the library: the save question opens for it. */
    val exported = MutableStateFlow<FileRef?>(null)

    override fun onCreate() {
        super.onCreate(); instance = this
        getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel("saves", "Files to save", NotificationManager.IMPORTANCE_HIGH).apply { description = "When another app saves a file into your CAD library" })
        runCatching { debugSignIn(this) }
        account()?.let { a -> token()?.let { open(a, it) } }
        pref("exported")?.split('|', limit = 2)?.takeIf { it.size == 2 }?.let { exported.value = FileRef(it[0], it[1]) }
    }

    fun pref(k: String): String? = prefs.getString(k, null)
    fun pref(k: String, v: String?) = prefs.edit(commit = true) { putString(k, v) }

    fun account(): Account? = pref("login")?.let { Account(pref("kind") ?: "gitea", pref("server") ?: "", it) }
    private fun open(a: Account, token: String) {
        val key = "${a.kind}|${a.server}|${a.login}".replace(Regex("[^A-Za-z0-9.]+"), "_")
        library = Library(Forge.make(a.kind, a.server, token, BuildConfig.APPROVER_TEAM), File(filesDir, "library/$key"))
    }
    fun signIn(a: Account, token: String) {
        prefs.edit(commit = true) { putString("kind", a.kind); putString("server", a.server); putString("login", a.login); putString("token", seal(token)); remove("repo"); remove("opened") }
        open(a, token); rootsChanged()
    }
    fun signOut() { prefs.edit(commit = true) { remove("login"); remove("token"); remove("repo"); remove("opened"); remove("exported") }; exported.value = null; library = null; rootsChanged() }
    private fun rootsChanged() = contentResolver.notifyChange(android.provider.DocumentsContract.buildRootsUri("$packageName.documents"), null)

    fun fileExported(ref: FileRef) {
        pref("exported", "${ref.repo}|${ref.path}"); exported.value = ref
        val pi = PendingIntent.getActivity(this, 1, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE)
        val n = NotificationCompat.Builder(this, "saves").setSmallIcon(R.drawable.ic_mark).setContentTitle("${ref.path.substringAfterLast('/')} is ready to save")
            .setContentText("Tap to say what changed and share it in ${ref.repo}.").setContentIntent(pi).setAutoCancel(true).setPriority(NotificationCompat.PRIORITY_HIGH).build()
        runCatching { getSystemService(NotificationManager::class.java).notify(1, n) }
    }
    fun exportHandled() { pref("exported", null); exported.value = null; getSystemService(NotificationManager::class.java).cancel(1) }

    // --- the access token, encrypted with a key that never leaves this device ---
    fun token(): String? = pref("token")?.let { runCatching { unseal(it) }.getOrNull() }
    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey("token", null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance("AES", "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder("token", KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT).setBlockModes("GCM").setEncryptionPaddings("NoPadding").build())
        }.generateKey()
    }
    private fun seal(s: String): String { val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }; return Base64.encodeToString(c.iv + c.doFinal(s.toByteArray()), Base64.NO_WRAP) }
    private fun unseal(s: String): String { val b = Base64.decode(s, Base64.NO_WRAP); val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, b, 0, 12)) }; return String(c.doFinal(b, 12, b.size - 12)) }

    companion object { lateinit var instance: App; private set }
}
