//! CAD Git Companion: the SolidCraft side of the CAD library.
//!
//! SolidCraft plugins have no network and can't run programs, so this plugin talks to the
//! companion app through the library folder the user grants at install (named `library`):
//! - it reads `_bridge/state.json`, which the companion keeps current (repos, forks, files, status);
//! - it writes requests into `_bridge/requests/`, which the companion carries out (save, commit,
//!   push, pull, lock, open, fork, new project).
//! The plugin needs no command groups: the companion does the saving and opening.

wit_bindgen::generate!({ path: "wit", world: "panel-plugin" });

use craft::plugin::types::{Datum, FieldFailure, PluginError, Value as Cell};
use craft::plugin::ui::{self, ButtonSpec, Column, Declarations, DockZone, Layout, Node, PanelSpec, SelectionMode, TableSpec, UiEvent, Widget};
use craft::plugin::{clock, files};
use serde_json::{Value, json};

const GRANT: &str = "library";
const STATE: &str = "_bridge/state.json";
const PANEL: &str = "library";

struct Plugin;

impl exports::craft::plugin::entry::Guest for Plugin {
    fn execute(entry: String, params: String) -> Result<String, PluginError> {
        let params: Value = serde_json::from_str(&params).map_err(|e| invalid("params", e))?;
        let reply = match entry.as_str() {
            // The panel: what the companion last reported.
            "library" => {
                let n = show_state()?;
                ui::show_panel(PANEL, true)?;
                json!({"rows": n})
            }
            "refresh" => {
                request(&json!({"action": "sync"}))?;
                json!({"rows": show_state()?})
            }
            // The open design.
            "save-commit" => {
                let message = params["message"].as_str().unwrap_or("").trim().to_string();
                if message.is_empty() {
                    return Err(invalid("message", "say what you changed; it becomes the history entry"));
                }
                let export_step = params["export_step"].as_bool().unwrap_or(true);
                request(&json!({"action": "commit_current", "message": message, "export_step": export_step}))?;
                json!({"queued": "commit", "note": "The companion app saves, commits and pushes; watch for its notification."})
            }
            "pull-current" => queued("pull_current", json!({"action": "pull_current"}))?,
            "lock-current" => queued("lock_current", json!({"action": "lock_current"}))?,
            "unlock-current" => queued("unlock_current", json!({"action": "unlock_current"}))?,
            // A row of the panel.
            "open" | "pull" | "lock" | "unlock" | "fork" | "show" | "update-fork" => {
                let row = selected(&params)?;
                let mut req = json!({"action": entry.replace('-', "_"), "repo": row["repo"], "file": row["file"]});
                if let Some(local) = row["local"].as_str().filter(|s| !s.is_empty()) {
                    req["path"] = json!(local);
                }
                if entry == "update-fork" && row["parent"].as_str().unwrap_or("").is_empty() {
                    return Err(invalid("row", "that repo isn't a fork"));
                }
                request(&req)?;
                json!({"queued": entry, "repo": row["repo"], "file": row["file"]})
            }
            "new-project" => {
                let name = params["name"].as_str().unwrap_or("").trim();
                if name.is_empty() {
                    return Err(invalid("name", "give the project a name"));
                }
                request(&json!({"action": "new_repo", "name": name,
                    "description": params["description"].as_str().unwrap_or(""),
                    "owner": params["group"].as_str().unwrap_or("")}))?;
                json!({"queued": "new_repo", "name": name})
            }
            "open-window" => queued("show", json!({"action": "show"}))?,
            _ => return Err(invalid("entry", format!("no entry `{entry}`"))),
        };
        Ok(reply.to_string())
    }
}

fn queued(what: &str, req: Value) -> Result<Value, PluginError> {
    request(&req)?;
    Ok(json!({"queued": what}))
}

/// Write one request file for the companion. Names are unique per run by the wall clock.
fn request(req: &Value) -> Result<(), PluginError> {
    let now = clock::now();
    let action = req["action"].as_str().unwrap_or("req");
    let path = format!("_bridge/requests/{now:020}-{action}.json");
    let mut body = req.clone();
    body["from"] = json!("solidcraft-plugin");
    body["at"] = json!(now);
    files::write_file(GRANT, &path, body.to_string().as_bytes())
}

fn read_state() -> Result<Value, PluginError> {
    match files::read_file(GRANT, STATE) {
        Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| invalid("state", e)),
        Err(PluginError::InvalidInput(_)) => Ok(json!({"rows": [], "missing": true})),
        Err(e) => Err(e),
    }
}

/// The row the person picked in the panel table: `row` is its id, "repo::file".
fn selected(params: &Value) -> Result<Value, PluginError> {
    let id = params["row"].as_str().ok_or_else(|| invalid("row", "select a repo or file in the CAD Library panel first"))?;
    let state = read_state()?;
    state["rows"]
        .as_array()
        .and_then(|rows| rows.iter().find(|r| row_id(r) == id).cloned())
        .ok_or_else(|| invalid("row", "that row is gone; press Refresh"))
}

fn row_id(r: &Value) -> String {
    format!("{}::{}", r["repo"].as_str().unwrap_or(""), r["file"].as_str().unwrap_or(""))
}

/// Fill the panel table from the state file.
fn show_state() -> Result<usize, PluginError> {
    let state = read_state()?;
    let mut cells = Vec::new();
    let text = |s: &str| Cell::Text(s.to_string());
    let rows = state["rows"].as_array().cloned().unwrap_or_default();
    if state.get("missing").is_some() {
        cells.push(Datum { path: "/rows/0/id".into(), value: text("none") });
        cells.push(Datum { path: "/rows/0/repo".into(), value: text("Start the CAD Git Companion app") });
        cells.push(Datum { path: "/rows/0/file".into(), value: text("(no library state yet)") });
    }
    for (i, r) in rows.iter().enumerate() {
        let get = |k: &str| r[k].as_str().unwrap_or("").to_string();
        let mut cell = |key: &str, v: String| cells.push(Datum { path: format!("/rows/{i}/{key}"), value: Cell::Text(v) });
        cell("id", row_id(r));
        cell("repo", get("repo"));
        cell("kind", get("kind"));
        cell("file", if get("file").is_empty() { "—".into() } else { get("file") });
        cell("state", get("state"));
    }
    ui::clear_data(PANEL)?;
    ui::set_data(PANEL, &cells)?;
    Ok(rows.len())
}

impl exports::craft::plugin::ui_provider::Guest for Plugin {
    /// Must match `runtime.ui` in plugin.json.
    fn describe() -> Declarations {
        let button = |label: &str, entry: &str| ButtonSpec { label: label.into(), icon: None, entry: entry.into() };
        let column = |key: &str, label: &str| Column { key: key.into(), label: label.into(), unit: None };
        let table = TableSpec {
            bind: "/rows".into(),
            row_id: "id".into(),
            columns: vec![column("repo", "Repo"), column("kind", "Main / fork"), column("file", "File"), column("state", "State")],
            select: SelectionMode::Single,
            on_select: None,
            on_edit: Some("open".into()),
        };
        let nodes = vec![
            Node { widget: Widget::Group(vec![1, 2, 3]) },
            Node { widget: Widget::Toolbar(vec![
                button("Refresh", "refresh"),
                button("Open", "open"),
                button("Download / Pull", "pull"),
                button("Lock", "lock"),
                button("Unlock", "unlock"),
            ]) },
            Node { widget: Widget::Toolbar(vec![
                button("Fork", "fork"),
                button("Update fork", "update-fork"),
                button("Show in library app", "show"),
            ]) },
            Node { widget: Widget::Table(table) },
        ];
        let panel = PanelSpec {
            id: PANEL.into(),
            title: "CAD Library".into(),
            zones: vec![DockZone::Left, DockZone::Right, DockZone::Bottom],
            layout: Layout { root: 0, nodes },
        };
        Declarations { ui_version: 1, panels: vec![panel], workspaces: vec![] }
    }

    fn on_event(_event: UiEvent) -> Result<(), PluginError> {
        Ok(())
    }

    fn on_enter(_workspace: String) -> Result<(), PluginError> {
        Ok(())
    }

    fn on_exit(_workspace: String) -> Result<(), PluginError> {
        Ok(())
    }
}

fn invalid(field: &str, reason: impl ToString) -> PluginError {
    PluginError::InvalidInput(FieldFailure { field: field.into(), reason: reason.to_string() })
}

export!(Plugin);
