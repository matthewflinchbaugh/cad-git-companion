@file:OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
package cadgit.app

import android.content.Intent
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.text.format.Formatter
import android.webkit.WebView
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.grid.*
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.automirrored.outlined.OpenInNew
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import cadgit.*
import cadgit.State
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

private val Accent = Color(android.graphics.Color.parseColor(BuildConfig.ACCENT))
private val Good = Color(0xFF2E9E5B); private val Warn = Color(0xFFD9822B); private val Bad = Color(0xFFD64545)

class MainActivity : ComponentActivity() {
    private val model: Model by viewModels()
    override fun onCreate(b: Bundle?) {
        enableEdgeToEdge(); super.onCreate(b)
        setContent {
            val dark = isSystemInDarkTheme()
            val scheme = if (dark) darkColorScheme(primary = Accent, onPrimary = Color.White, background = Color(0xFF15181C), surface = Color(0xFF15181C), surfaceContainer = Color(0xFF1E2227), surfaceContainerLow = Color(0xFF1E2227), surfaceContainerHigh = Color(0xFF272C32), secondaryContainer = Accent.copy(alpha = .28f), onSecondaryContainer = Color.White)
                else lightColorScheme(primary = Accent, onPrimary = Color.White, background = Color(0xFFF4F6F9), surface = Color(0xFFF4F6F9), surfaceContainer = Color.White, surfaceContainerLow = Color.White, surfaceContainerHigh = Color.White, secondaryContainer = Accent.copy(alpha = .14f), onSecondaryContainer = Color(0xFF1B1F24))
            MaterialTheme(scheme) { Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) { Main(model) } }
        }
    }
    override fun onResume() { super.onResume(); model.resumed() }
}

@Composable private fun Main(m: Model) {
    val u by m.ui.collectAsStateWithLifecycle(); val ctx = LocalContext.current; val snack = remember { SnackbarHostState() }
    LaunchedEffect(u.message) { u.message?.let { m.clearMessage(); snack.showSnackbar(it, duration = SnackbarDuration.Long) } }
    u.error?.let { AlertDialog(m::clearError, { TextButton(m::clearError) { Text("OK") } }, title = { Text("That didn't work") }, text = { Text(it) }) }
    u.update?.let { r -> AlertDialog(m::skipUpdate, { Button({ m.install(ctx, r) }) { Text("Update") } }, dismissButton = { TextButton(m::skipUpdate) { Text("Later") } }, title = { Text("Version ${r.version} is available") }, text = { Text("You have ${BuildConfig.VERSION_NAME}. Android will ask you to confirm the install.") }) }
    if (u.account == null) { SignIn(m, u); return }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(Unit) { if (Build.VERSION.SDK_INT >= 33) ask.launch(android.Manifest.permission.POST_NOTIFICATIONS) }
    BackHandler(u.repo != null || u.screen != Screen.PROJECTS) { m.back() }
    SaveDialogs(m, u)
    BoxWithConstraints {
        val wide = maxWidth >= 840.dp
        val tabs = listOf(Triple(Screen.PROJECTS, "Projects", Icons.Outlined.GridView), Triple(Screen.APPROVALS, "Approvals", Icons.Outlined.TaskAlt), Triple(Screen.SETTINGS, "Settings", Icons.Outlined.Settings))
        Scaffold(snackbarHost = { SnackbarHost(snack) }, containerColor = MaterialTheme.colorScheme.background,
            bottomBar = { if (!wide) NavigationBar { tabs.forEach { (s, t, i) -> NavigationBarItem(u.screen == s, { m.go(s) }, { Icon(i, null) }, label = { Text(t) }) } } }) { pad ->
            Row(Modifier.padding(pad).fillMaxSize()) {
                if (wide) NavigationRail(containerColor = MaterialTheme.colorScheme.surfaceContainer) { Spacer(Modifier.height(12.dp)); tabs.forEach { (s, t, i) -> NavigationRailItem(u.screen == s, { m.go(s) }, { Icon(i, null) }, label = { Text(t) }) } }
                Column(Modifier.fillMaxSize()) {
                    if (u.busy != null) LinearProgressIndicator(Modifier.fillMaxWidth().height(3.dp)) else Spacer(Modifier.height(3.dp))
                    if (u.offline) Text("Can't reach the server. You can still open files that are on this device.", Modifier.fillMaxWidth().background(Warn.copy(alpha = .18f)).padding(16.dp, 8.dp), style = MaterialTheme.typography.bodyMedium)
                    when (u.screen) { Screen.PROJECTS -> if (u.repo == null) Projects(m, u) else Project(m, u, wide); Screen.APPROVALS -> Approvals(m, u); Screen.SETTINGS -> SettingsPage(m, u) }
                }
            }
        }
    }
}

// --- sign in ---
@Composable private fun SignIn(m: Model, u: Ui) {
    val ctx = LocalContext.current; val fixed = BuildConfig.SERVER.isNotEmpty()
    var kind by rememberSaveable { mutableStateOf(BuildConfig.KIND) }; var server by rememberSaveable { mutableStateOf(BuildConfig.SERVER) }; var token by remember { mutableStateOf("") }
    Column(Modifier.fillMaxSize().safeDrawingPadding().verticalScroll(rememberScrollState()).padding(24.dp), Arrangement.Center, Alignment.CenterHorizontally) {
        Column(Modifier.widthIn(max = 480.dp), Arrangement.spacedBy(14.dp)) {
            Text(BuildConfig.APP_NAME, style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.SemiBold)
            Text(if (fixed) "Sign in to ${BuildConfig.SERVER.substringAfter("://")}" else "Connect to the server that holds your CAD projects.", color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (!fixed) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) { listOf("gitea" to "Gitea / Forgejo", "github" to "GitHub", "gitlab" to "GitLab").forEach { (k, l) -> FilterChip(kind == k, { kind = k }, { Text(l) }) } }
                OutlinedTextField(server, { server = it }, Modifier.fillMaxWidth(), label = { Text("Server address") }, singleLine = true, placeholder = { Text(when (kind) { "github" -> "github.com"; "gitlab" -> "gitlab.com"; else -> "http://192.168.1.20 or git.example.com" }) })
            }
            OutlinedTextField(token, { token = it }, Modifier.fillMaxWidth(), label = { Text("Access token") }, singleLine = true, visualTransformation = PasswordVisualTransformation())
            Text(when (kind) { "github" -> "Make one under Settings › Developer settings › Personal access tokens (classic), with \"repo\" and \"read:org\" ticked."; "gitlab" -> "Make one under Preferences › Access tokens, with \"api\" ticked."; else -> "Make one under Settings › Applications. Set repository, organization, issue and user to Read and Write." }, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            val s = server.trim().trimEnd('/').let { if (it.isEmpty()) when (kind) { "github" -> "https://github.com"; "gitlab" -> "https://gitlab.com"; else -> "" } else if ("://" in it) it else "http://$it" }
            if (s.startsWith("http://") && s.length > 7) Text("This server isn't encrypted. Only use it on a network or VPN you trust.", style = MaterialTheme.typography.bodySmall, color = Warn)
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                Button({ m.signIn(kind, server, token) }, enabled = u.busy == null) { Text(u.busy ?: "Sign in") }
                TextButton({ runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(Forge.make(kind, s, "").tokenPage))) } }, enabled = s.length > 7) { Text("Get a token") }
            }
        }
    }
}

// --- projects ---
@Composable private fun Projects(m: Model, u: Ui) {
    var new by rememberSaveable { mutableStateOf(false) }
    if (new) NewProject(u, { new = false }) { n, d, o -> new = false; m.create(n, d, o) }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        Row(Modifier.padding(vertical = 10.dp), Arrangement.spacedBy(10.dp), Alignment.CenterVertically) {
            OutlinedTextField(u.query, m::search, Modifier.weight(1f), placeholder = { Text("Search projects") }, leadingIcon = { Icon(Icons.Outlined.Search, null) }, singleLine = true, shape = RoundedCornerShape(14.dp),
                trailingIcon = { if (u.query.isNotEmpty()) IconButton({ m.search("") }) { Icon(Icons.Outlined.Close, "Clear") } })
            IconButton({ m.refresh() }) { Icon(Icons.Outlined.Refresh, "Refresh") }
            Button({ new = true }) { Icon(Icons.Outlined.Add, null); Spacer(Modifier.width(6.dp)); Text("New") }
        }
        val groups = u.repos.map { it.owner }.distinct().sortedBy { it.lowercase() }
        Row(Modifier.horizontalScroll(rememberScrollState()), Arrangement.spacedBy(8.dp)) {
            FilterChip(u.group == null, { m.group(null) }, { Text("All") })
            if (u.onDevice.isNotEmpty()) FilterChip(u.group == "*", { m.group("*") }, { Text("On this device") }, leadingIcon = { Icon(Icons.Outlined.DownloadDone, null, Modifier.size(18.dp)) })
            groups.forEach { g -> FilterChip(u.group == g, { m.group(g) }, { Text(g) }) }
        }
        val words = u.query.lowercase().split(' ').filter { it.isNotBlank() }
        val shown = u.repos.filter { r -> (u.group == null || (u.group == "*" && r.fullName in u.onDevice) || r.owner == u.group) && words.all { it in "${r.fullName} ${r.description}".lowercase() } }
        if (shown.isEmpty() && u.busy == null) Empty(if (u.repos.isEmpty()) "No projects yet. Tap New to make the first one." else "No projects match.")
        LazyVerticalGrid(GridCells.Adaptive(220.dp), contentPadding = PaddingValues(top = 10.dp, bottom = 24.dp), horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            items(shown, { it.fullName }) { r ->
                Card({ m.open(r.fullName) }, colors = CardDefaults.cardColors(MaterialTheme.colorScheme.surfaceContainer), shape = RoundedCornerShape(16.dp)) {
                    Column(Modifier.padding(16.dp).heightIn(min = 104.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Box(Modifier.size(36.dp).clip(RoundedCornerShape(10.dp)).background(Accent.copy(alpha = .15f)), Alignment.Center) { Icon(if (r.fork) Icons.Outlined.ForkRight else Icons.Outlined.ViewInAr, null, tint = Accent) }
                            Spacer(Modifier.width(10.dp)); Text(r.owner, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        Spacer(Modifier.height(10.dp)); Text(r.description.ifEmpty { r.name }, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        val n = u.unsaved[r.fullName]?.size ?: 0
                        if (n > 0) Tag("$n unsaved", Warn) else if (r.fullName in u.onDevice) Tag("On this device", Good)
                    }
                }
            }
        }
    }
}
@Composable private fun Empty(t: String) = Box(Modifier.fillMaxWidth().padding(40.dp), Alignment.Center) { Text(t, color = MaterialTheme.colorScheme.onSurfaceVariant) }
@Composable private fun Tag(t: String, c: Color) = Text(t, Modifier.padding(top = 6.dp).clip(RoundedCornerShape(6.dp)).background(c.copy(alpha = .16f)).padding(8.dp, 2.dp), color = c, style = MaterialTheme.typography.labelMedium)

@Composable private fun NewProject(u: Ui, close: () -> Unit, ok: (String, String, String) -> Unit) {
    var name by rememberSaveable { mutableStateOf("") }; var desc by rememberSaveable { mutableStateOf("") }; val owners = u.orgs + listOfNotNull(u.account?.login)
    var owner by rememberSaveable { mutableStateOf(u.group?.takeIf { it in owners } ?: owners.firstOrNull() ?: "") }
    AlertDialog(close, { Button({ ok(name, desc, owner) }, enabled = name.isNotBlank()) { Text("Create") } }, dismissButton = { TextButton(close) { Text("Cancel") } }, title = { Text("New project") }, text = {
        Column(Modifier.verticalScroll(rememberScrollState()), Arrangement.spacedBy(10.dp)) {
            OutlinedTextField(name, { name = it }, label = { Text("Name") }, singleLine = true, supportingText = { if (name.isNotBlank()) Text("Stored as ${Rules.slug(name)}") }); OutlinedTextField(desc, { desc = it }, label = { Text("Description (optional)") })
            Text("In", style = MaterialTheme.typography.labelLarge); FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) { owners.forEach { o -> FilterChip(owner == o, { owner = o }, { Text(o) }) } }
        } })
}

// --- one project ---
@Composable private fun Project(m: Model, u: Ui, wide: Boolean) {
    val r = u.repos.firstOrNull { it.fullName == u.repo }; val ctx = LocalContext.current
    var menu by remember { mutableStateOf(false) }; var ask by remember { mutableStateOf<String?>(null) }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { if (it.isNotEmpty()) m.addFiles(it) }
    val pre = if (u.folder.isEmpty()) "" else u.folder + "/"; val under = u.rows.filter { it.path.startsWith(pre) }
    val get = under.filter { it.state == State.REMOTE || it.state == State.OUTDATED }; val unsaved = u.rows.count { it.unsaved }; val here = u.rows.filter { it.onDevice }
    when (ask) {
        "remove" -> Confirm("Remove this project from this device?", if (unsaved > 0) "$unsaved files have changes that were never saved to the server. Removing deletes those changes for good." else "The server keeps everything. You can download it again any time.", if (unsaved > 0) "Delete my changes" else "Remove", { ask = null }) { ask = null; m.removeLocal(here.map { it.path }) }
        "fork" -> Confirm("Make your own copy?", "You get a separate copy under your name to try things in. You can offer your changes to the original later.", "Make a copy", { ask = null }) { ask = null; m.fork() }
        "offer" -> Say("Offer your changes to the original", "What did you change?", "Send", { ask = null }) { ask = null; m.offer(it) }
    }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().padding(8.dp, 6.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton({ m.back() }) { Icon(Icons.AutoMirrored.Outlined.ArrowBack, "Back") }
            Column(Modifier.weight(1f)) {
                Text(r?.description?.ifEmpty { r.name } ?: u.repo!!, style = MaterialTheme.typography.titleLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(u.repo!! + (if (u.folder.isEmpty()) "" else " / " + u.folder.replace("/", " / ")), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            if (unsaved > 0) Button(m::askSave, enabled = u.busy == null) { Icon(Icons.Outlined.CloudUpload, null); Spacer(Modifier.width(6.dp)); Text("Save $unsaved") }
            IconButton({ pick.launch(arrayOf("*/*")) }) { Icon(Icons.Outlined.Add, "Add files") }
            Box {
                IconButton({ menu = true }) { Icon(Icons.Outlined.MoreVert, "More") }
                DropdownMenu(menu, { menu = false }) {
                    @Composable fun item(t: String, i: ImageVector, on: Boolean = true, f: () -> Unit) = DropdownMenuItem({ Text(t) }, { menu = false; f() }, leadingIcon = { Icon(i, null) }, enabled = on && u.busy == null)
                    item(if (u.folder.isEmpty()) "Download everything (${get.size})" else "Download this folder (${get.size})", Icons.Outlined.Download, get.isNotEmpty()) { m.download(get.map { it.path }) }
                    item("Refresh", Icons.Outlined.Refresh) { m.refresh() }
                    item("Make my own copy (fork)", Icons.Outlined.ForkRight) { ask = "fork" }
                    if (r?.fork == true) item("Offer my changes to the original", Icons.Outlined.Merge) { ask = "offer" }
                    item("Remove from this device", Icons.Outlined.PhonelinkErase, here.isNotEmpty()) { ask = "remove" }
                    r?.let { item("Open in the browser", Icons.AutoMirrored.Outlined.OpenInNew) { runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(r.htmlUrl))) } } }
                }
            }
        }
        val sel = u.rows.firstOrNull { it.path == u.selected }
        if (wide) Row(Modifier.fillMaxSize()) { Files(m, u, pre, under, Modifier.weight(.46f)); VerticalDivider(); Box(Modifier.weight(.54f)) { if (sel != null) Details(m, u, sel) else Empty("Pick a file to see it here.") } }
        else if (sel != null) Details(m, u, sel) else Files(m, u, pre, under, Modifier.fillMaxSize())
    }
}

/** Server times are in UTC or the author's zone: show this device's day. */
private fun day(s: String) = runCatching { java.time.OffsetDateTime.parse(s).atZoneSameInstant(java.time.ZoneId.systemDefault()).toLocalDate().toString() }.getOrDefault(s.take(10))
private fun color(s: State) = when (s) { State.CURRENT -> Good; State.CHANGED, State.NEW, State.OUTDATED -> Warn; State.CONFLICT -> Bad; else -> Color.Gray }

@Composable private fun Files(m: Model, u: Ui, pre: String, under: List<Row>, mod: Modifier) {
    val dirs = under.map { it.path.removePrefix(pre) }.filter { '/' in it }.map { it.substringBefore('/') }.distinct().sortedWith(compareBy({ it == Rules.REFERENCE }, { it.lowercase() })); val files = under.filter { '/' !in it.path.removePrefix(pre) }
    if (under.isEmpty()) { Box(mod) { Empty(if (u.rowsFor != u.repo) "Loading…" else "This project is empty. Tap + to add files.") }; return }
    LazyColumn(mod.fillMaxHeight(), contentPadding = PaddingValues(bottom = 24.dp)) {
        items(dirs, { "d/$it" }) { d ->
            val inside = under.filter { it.path.startsWith("$pre$d/") }
            ListItem({ Text(if (d == Rules.REFERENCE) "Originals (read-only)" else d) }, Modifier.clickable { m.folder(pre + d) }, supportingContent = { Text("${inside.size} file" + (if (inside.size == 1) "" else "s") + inside.count { it.unsaved }.let { if (it > 0) ", $it unsaved" else "" }) },
                leadingContent = { Icon(Icons.Outlined.Folder, null, tint = Accent) }, colors = ListItemDefaults.colors(containerColor = Color.Transparent))
        }
        items(files, { "f/${it.path}" }) { f ->
            val s = f.path == u.selected
            ListItem({ Text(Rules.name(f.path)) }, Modifier.clickable { m.select(f.path) },
                supportingContent = { Row(verticalAlignment = Alignment.CenterVertically) { Box(Modifier.size(8.dp).clip(RoundedCornerShape(4.dp)).background(color(f.state))); Spacer(Modifier.width(6.dp)); Text((if (f.waiting) "waiting for approval" else f.state.label) + size(f.size)) } },
                leadingContent = { Icon(if (Rules.ext(f.path) in Rules.CAD) Icons.Outlined.ViewInAr else Icons.Outlined.Description, null) },
                trailingContent = f.lock?.let { { Row(verticalAlignment = Alignment.CenterVertically) { Icon(Icons.Outlined.Lock, null, Modifier.size(16.dp)); Text(" " + if (it.owner == u.account?.login) "you" else it.owner, style = MaterialTheme.typography.labelMedium) } } },
                colors = ListItemDefaults.colors(containerColor = if (s) MaterialTheme.colorScheme.secondaryContainer else Color.Transparent))
        }
    }
}
@Composable private fun size(n: Long) = if (n > 0) " · " + Formatter.formatShortFileSize(LocalContext.current, n) else ""

@Composable private fun Details(m: Model, u: Ui, f: Row) {
    val ctx = LocalContext.current; val ext = Rules.ext(f.path); val ref = Rules.isReference(f.path); val idle = u.busy == null; var ask by remember(f.path) { mutableStateOf<String?>(null) }
    when (ask) {
        "remove" -> Confirm("Remove from this device?", if (f.unsaved || f.state == State.LOCAL) "This version was never saved to the server. Removing deletes it for good." else "The server keeps it.", if (f.unsaved || f.state == State.LOCAL) "Delete for good" else "Remove", { ask = null }) { ask = null; m.removeLocal(listOf(f.path)) }
        "delete" -> Say("Delete ${Rules.name(f.path)} for everyone?", "Why is it being deleted? Older versions stay in the history.", "Delete", { ask = null }) { ask = null; m.deleteOnServer(f.path, it) }
        "latest" -> Confirm("Drop your changes?", "You get the server's version. Yours is set aside on this device.", "Take the latest", { ask = null }) { ask = null; m.resolve(f.path, false) }
        "break" -> Confirm("Break ${f.lock?.owner}'s lock?", "They may be working on it right now. Check with them first.", "Break the lock", { ask = null }) { ask = null; m.unlock(f.path, true) }
    }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp, 8.dp, 20.dp, 32.dp), Arrangement.spacedBy(12.dp)) {
        Text(Rules.name(f.path), style = MaterialTheme.typography.headlineSmall)
        Text((if (f.waiting) "Your version is waiting for approval" else f.state.label.replaceFirstChar { it.uppercase() }) + size(f.size), color = color(f.state).takeIf { it != Color.Gray } ?: MaterialTheme.colorScheme.onSurfaceVariant)
        f.lock?.let { Text(if (it.owner == u.account?.login) "You have this design locked, so nobody else can save over it." else "${it.owner} is working on this design. You can look, but not save.", color = Warn) }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (ext in CadProvider.SOLIDCRAFT && m.hasSolidCraft()) Button({ m.openIn(ctx, f.path, true) }, enabled = idle) { Icon(Icons.Outlined.ViewInAr, null); Spacer(Modifier.width(6.dp)); Text("Open in SolidCraft") }
            if (f.unsaved) FilledTonalButton({ m.askSave() }, enabled = idle) { Text("Save…") }
            if (!f.onDevice && f.sha != null || f.state == State.OUTDATED) FilledTonalButton({ m.download(listOf(f.path)) }, enabled = idle) { Text(if (f.state == State.OUTDATED) "Get the newer version" else "Download") }
            if (f.state == State.CHANGED || f.state == State.CONFLICT) OutlinedButton({ ask = "latest" }, enabled = idle) { Text("Undo my changes") }
            OutlinedButton({ m.openIn(ctx, f.path, false) }, enabled = idle) { Text("Open with…") }
            if (f.sha != null && !ref && Rules.isLockable(f.path)) when (f.lock?.owner) {
                null -> OutlinedButton({ m.lock(f.path) }, enabled = idle) { Text("Lock") }
                u.account?.login -> OutlinedButton({ m.unlock(f.path, false) }, enabled = idle) { Text("Unlock") }
                else -> if (u.approver) OutlinedButton({ ask = "break" }, enabled = idle) { Text("Break the lock") }
            }
            if (f.onDevice) OutlinedButton({ ask = "remove" }, enabled = idle) { Text("Remove from device") }
            if (f.sha != null && !ref) TextButton({ ask = "delete" }, enabled = idle) { Text("Delete for everyone", color = Bad) }
        }
        if (ext in Rules.MASTER && !ref) Text("To save from SolidCraft: export as STEP, then choose ${BuildConfig.LIBRARY_NAME} and tap this file.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        if (ext in Model.PREVIEWS) u.preview?.let { Preview(it) } ?: Text(if (f.onDevice) "" else "Download it to see a preview.", style = MaterialTheme.typography.bodySmall)
        Text("History", style = MaterialTheme.typography.titleMedium)
        val h = u.history
        if (h == null) Text(if (u.busy != null) "Loading…" else "Not available right now.") else if (h.isEmpty()) Text("Not saved to the server yet.")
        h?.forEach { c -> Column { Text(c.message.lineSequence().firstOrNull() ?: ""); Text("${c.author} · ${day(c.date)}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) } }
    }
}

@Composable private fun Preview(f: File) {
    val box = Modifier.fillMaxWidth().height(360.dp).clip(RoundedCornerShape(16.dp)).background(MaterialTheme.colorScheme.surfaceContainer); val dark = isSystemInDarkTheme()
    val data by produceState<Any?>(null, f, f.lastModified()) {
        value = withContext(Dispatchers.IO) { try { when (Rules.ext(f.name)) {
            "stl", "3mf" -> MeshReader.read(f)
            "svg" -> "svg"
            "md", "txt" -> f.inputStream().use { String(it.readNBytes(20_000)) }
            else -> { val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }; BitmapFactory.decodeFile(f.path, o); o.inSampleSize = maxOf(1, maxOf(o.outWidth, o.outHeight) / 2000); o.inJustDecodeBounds = false; BitmapFactory.decodeFile(f.path, o)?.asImageBitmap() ?: IllegalStateException("This picture can't be read.") }
        } } catch (e: OutOfMemoryError) { IllegalStateException("This file is too big to preview here.") } catch (e: Exception) { e } }
    }
    when (val d = data) {
        null -> Box(box, Alignment.Center) { CircularProgressIndicator() }
        is Exception -> Text("No preview: ${d.message}", color = MaterialTheme.colorScheme.onSurfaceVariant)
        is Mesh -> key(d) { AndroidView({ c -> MeshView(c, d, floatArrayOf(Accent.red, Accent.green, Accent.blue), if (dark) floatArrayOf(.12f, .135f, .153f) else floatArrayOf(1f, 1f, 1f)) }, box) }
        is androidx.compose.ui.graphics.ImageBitmap -> Image(d, null, box)
        // Scripts stay off and the page has no web address, so a drawing can't run anything or call out.
        "svg" -> key(f) { AndroidView({ c -> WebView(c).apply { settings.javaScriptEnabled = false; settings.blockNetworkLoads = true; settings.allowFileAccess = false; settings.allowContentAccess = false; settings.builtInZoomControls = true; settings.displayZoomControls = false
            settings.useWideViewPort = true; settings.loadWithOverviewMode = true
            val b64 = { b: ByteArray -> android.util.Base64.encodeToString(b, android.util.Base64.NO_WRAP) }
            loadData(b64("<html><body style='margin:0;background:#fff'><img style='position:fixed;width:100%;height:100%;object-fit:contain' src='data:image/svg+xml;base64,${b64(f.readBytes())}'></body></html>".toByteArray()), "text/html", "base64") } }, box) }
        else -> Text(d.toString(), box.height(IntrinsicSize.Min).padding(14.dp), style = MaterialTheme.typography.bodyMedium)
    }
}

// --- dialogs ---
@Composable private fun Confirm(title: String, text: String, yes: String, close: () -> Unit, ok: () -> Unit) = AlertDialog(close, { Button(ok) { Text(yes) } }, dismissButton = { TextButton(close) { Text("Cancel") } }, title = { Text(title) }, text = { Text(text) })
@Composable private fun Say(title: String, hint: String, yes: String, close: () -> Unit, needed: Boolean = true, ok: (String) -> Unit) {
    var t by rememberSaveable { mutableStateOf("") }
    AlertDialog(close, { Button({ ok(t) }, enabled = !needed || t.isNotBlank()) { Text(yes) } }, dismissButton = { TextButton(close) { Text("Cancel") } }, title = { Text(title) }, text = { Column(verticalArrangement = Arrangement.spacedBy(10.dp)) { Text(hint); OutlinedTextField(t, { t = it }, Modifier.fillMaxWidth()) } })
}
@Composable private fun SaveDialogs(m: Model, u: Ui) {
    u.blocked?.let { b ->
        val s = b.stale.firstOrNull()
        AlertDialog(m::closeBlocked, { if (s != null) Button({ m.resolve(s.path, true) }) { Text("Keep mine as a copy") } else Button(m::closeBlocked) { Text("OK") } },
            dismissButton = { if (s != null) Row { TextButton({ m.resolve(s.path, false) }) { Text("Take the latest") }; TextButton(m::closeBlocked) { Text("Cancel") } } },
            title = { Text(if (s != null) "Someone saved a newer version" else "This design is locked") },
            text = { Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                b.stale.forEach { Text("${Rules.name(it.path)}: ${it.who} saved it on ${day(it.date)}" + if (it.message.isEmpty()) "" else " (\"${it.message}\")") }; b.locked.forEach { Text("${Rules.name(it.path)}: locked by ${it.owner}") }
                Text(if (s != null) "Saving yours now would undo that, so nothing was sent." else "Nothing was sent. Your version stays on this device until they unlock it.")
            } })
    }
    val paths = u.saving ?: return
    if (paths.isEmpty()) { LaunchedEffect(Unit) { m.cancelSave() }; return }
    key(paths) {
        var text by rememberSaveable { mutableStateOf("") }; var on by remember { mutableStateOf(paths.toSet()) }
        val exp = u.exported; val olds = remember { if (exp != null) m.replaceable(exp) else emptyList() }; var old by remember { mutableStateOf<String?>(null) }; var all by remember { mutableStateOf(false) }
        AlertDialog({}, { Button({ m.save(text, paths.filter { it in on }, old?.let { exp!! to it }) }, enabled = text.isNotBlank() && on.isNotEmpty() && u.busy == null) { Text("Save") } }, dismissButton = { TextButton(m::cancelSave) { Text("Not now") } },
            title = { Text("What changed?") }, text = { Column(Modifier.verticalScroll(rememberScrollState()), Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(text, { text = it }, Modifier.fillMaxWidth(), placeholder = { Text("For example: moved the mounting holes 5 mm") })
                if (olds.isNotEmpty()) {
                    Text("${Rules.name(exp!!)} is a new file name. Is it:", style = MaterialTheme.typography.labelLarge)
                    @Composable fun opt(v: String?, t: String) = Row(Modifier.fillMaxWidth().clickable { old = v }, verticalAlignment = Alignment.CenterVertically) { RadioButton(old == v, { old = v }); Text(t) }
                    opt(null, "A new file"); olds.take(if (all) 200 else 3).forEach { opt(it, "The next version of $it") }; if (!all && olds.size > 3) TextButton({ all = true }) { Text("Show ${olds.size - 3} more") }
                } else paths.forEach { p -> Row(Modifier.fillMaxWidth().clickable { on = if (p in on) on - p else on + p }, verticalAlignment = Alignment.CenterVertically) { Checkbox(p in on, { on = if (it) on + p else on - p }); Text(p) } }
            } })
    }
}

// --- approvals ---
@Composable private fun Approvals(m: Model, u: Ui) {
    var ask by remember { mutableStateOf<Pair<String, ChangeRequest>?>(null) }; val ctx = LocalContext.current
    ask?.let { (k, c) -> when (k) {
        "yes" -> Say("Approve and update the main version?", "Add a note if you like.", "Approve", { ask = null }, false) { ask = null; m.approve(c, it) }
        "back" -> Say("Send it back to ${c.pull.author}?", "What should they change?", "Send back", { ask = null }) { ask = null; m.sendBack(c, it) }
        else -> Confirm("Withdraw this change?", "The main version stays as it is. Files saved from this device stay here, marked as unsaved.", "Withdraw", { ask = null }) { ask = null; m.withdraw(c) }
    } }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        Row(Modifier.padding(vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) { Text("Changes waiting for approval", Modifier.weight(1f), style = MaterialTheme.typography.titleLarge); IconButton({ m.loadChanges() }) { Icon(Icons.Outlined.Refresh, "Refresh") } }
        val l = u.changes
        if (l == null) { Empty(if (u.busy != null) "Loading…" else "Couldn't load them. Tap refresh."); return }
        if (l.isEmpty()) Empty("Nothing is waiting.")
        LazyColumn(contentPadding = PaddingValues(bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) { items(l, { "${it.repo}#${it.pull.number}" }) { c ->
            Card(colors = CardDefaults.cardColors(MaterialTheme.colorScheme.surfaceContainer), shape = RoundedCornerShape(16.dp)) { Column(Modifier.fillMaxWidth().padding(16.dp), Arrangement.spacedBy(6.dp)) {
                Text(c.pull.title, style = MaterialTheme.typography.titleMedium); Text("${c.repo} · ${if (c.mine) "you" else c.pull.author} · ${day(c.pull.updated)}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Tag(c.status, if (c.status == "sent back") Bad else if (c.status == "approved") Good else Warn); if (c.notes.isNotBlank()) Text(c.notes); c.problems.forEach { Text(it, color = Bad) }
                c.files.forEach { f -> Row(verticalAlignment = Alignment.CenterVertically) { Text("${f.path} (${f.status})", Modifier.weight(1f)); if (f.status != "deleted") TextButton({ m.lookAt(ctx, c, f.path) }, enabled = u.busy == null) { Text("Look at it") } } }
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (c.canApprove) Button({ ask = "yes" to c }, enabled = u.busy == null && c.problems.isEmpty() && c.status != "sent back") { Text(if (c.mine) "Approve my own change" else "Approve & update main") }
                    if (c.canApprove && !c.mine) OutlinedButton({ ask = "back" to c }, enabled = u.busy == null) { Text("Send back") }
                    if (c.mine) OutlinedButton({ ask = "no" to c }, enabled = u.busy == null) { Text("Withdraw") }
                }
            } }
        } }
    }
}

// --- settings ---
@Composable private fun SettingsPage(m: Model, u: Ui) {
    var out by remember { mutableStateOf(false) }
    if (out) Confirm("Sign out?", "Files on this device stay, and come back when you sign in again with the same account.", "Sign out", { out = false }) { out = false; m.signOut() }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp), Arrangement.spacedBy(12.dp)) {
        Text("Settings", style = MaterialTheme.typography.titleLarge); Text("Signed in as ${u.account?.login} on ${u.account?.server}"); OutlinedButton({ out = true }) { Text("Sign out") }
        HorizontalDivider(); Text("Version ${BuildConfig.VERSION_NAME}"); OutlinedButton({ m.checkUpdate(true) }) { Text("Check for a newer version") }
        HorizontalDivider(); Text("Saving from SolidCraft", style = MaterialTheme.typography.titleMedium)
        Text("1. Open a design here with Open in SolidCraft.\n2. In SolidCraft, export it as STEP.\n3. Choose ${BuildConfig.LIBRARY_NAME} in the side menu. The project you opened last is at the top.\n4. Tap the file to replace it, or give it a new name.\n5. Come back here and say what changed.")
        Text("SolidCraft's own Save keeps a private copy inside SolidCraft. It doesn't reach the project.", color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
