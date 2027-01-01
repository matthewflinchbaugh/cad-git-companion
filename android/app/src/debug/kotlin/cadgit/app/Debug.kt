package cadgit.app

import java.io.File

/** Test builds only: sign in from files/test-signin (kind, server, login, token on a line each), then delete it. */
internal fun debugSignIn(app: App) {
    val f = File(app.filesDir, "test-signin"); if (!f.exists()) return
    val (kind, server, login, token) = f.readLines(); f.delete(); app.signIn(Account(kind, server, login), token)
}
