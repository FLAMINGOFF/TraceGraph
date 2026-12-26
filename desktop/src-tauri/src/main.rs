#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod replay;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Write},
    process::{Child, ChildStdin, Command, Stdio},
    sync::{
        atomic::{AtomicU64, Ordering},
        mpsc, Arc, Mutex,
    },
    time::Duration,
};
use tauri::{Manager, State};

type Answer = Result<Value, String>;
type Pending = Arc<Mutex<HashMap<u64, mpsc::Sender<Answer>>>>;
static NEXT_ID: AtomicU64 = AtomicU64::new(1);

struct Engine {
    process: Mutex<Child>,
    input: Mutex<Option<ChildStdin>>,
    pending: Pending,
    watches: Mutex<HashMap<u64, (String, String, String)>>,
}

impl Engine {
    fn start(root: &std::path::Path) -> std::io::Result<Self> {
        let exe = std::env::current_exe()?
            .with_file_name(format!("tracegraph-engine{}", std::env::consts::EXE_SUFFIX));
        Self::with_binary(root, &exe)
    }

    fn with_binary(root: &std::path::Path, exe: &std::path::Path) -> std::io::Result<Self> {
        let mut cmd = Command::new(exe);
        cmd.args(["ipc", "--root"])
            .arg(root)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
        }
        let mut child = cmd.spawn()?;
        let input = child.stdin.take().expect("piped stdin");
        let output = child.stdout.take().expect("piped stdout");
        let pending: Pending = Arc::default();
        let handlers = pending.clone();
        std::thread::spawn(move || {
            for line in BufReader::new(output).lines().map_while(Result::ok) {
                let Ok(reply) = serde_json::from_str::<Value>(&line) else {
                    break;
                };
                let Some(id) = reply["request_id"].as_u64() else {
                    break;
                };
                if let Some(tx) = handlers.lock().unwrap().remove(&id) {
                    let answer = if reply["protocol"] != 1 {
                        Err("PROTOCOL_MISMATCH".into())
                    } else if let Some(code) = reply["error"].as_str() {
                        Err(code.to_owned())
                    } else {
                        Ok(reply["result"].clone())
                    };
                    let _ = tx.send(answer);
                }
            }
            for (_, tx) in handlers.lock().unwrap().drain() {
                let _ = tx.send(Err("ENGINE_CLOSED".into()));
            }
        });
        Ok(Self {
            process: Mutex::new(child),
            input: Mutex::new(Some(input)),
            pending,
            watches: Mutex::new(HashMap::new()),
        })
    }

    fn request(&self, method: &str, params: Value) -> Answer {
        let id = NEXT_ID.fetch_add(1, Ordering::Relaxed);
        let frame = json!({"protocol":1, "request_id":id, "method":method, "params":params});
        let (tx, rx) = mpsc::channel();
        self.pending.lock().unwrap().insert(id, tx);
        let result = {
            let mut input = self.input.lock().unwrap();
            let writer = input.as_mut().expect("stdin held while engine is in use");
            writeln!(writer, "{frame}").and_then(|_| writer.flush())
        };
        if result.is_err() {
            self.pending.lock().unwrap().remove(&id);
            return Err("ENGINE_CLOSED".into());
        }
        rx.recv_timeout(Duration::from_secs(3600))
            .unwrap_or_else(|_| {
                self.pending.lock().unwrap().remove(&id);
                Err("ENGINE_TIMEOUT".into())
            })
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        // Close stdin first so the frozen engine can clean its extraction directory.
        if let Ok(input) = self.input.get_mut() {
            drop(input.take());
        }
        if let Ok(child) = self.process.get_mut() {
            for _ in 0..100 {
                if matches!(child.try_wait(), Ok(Some(_))) {
                    return;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

#[tauri::command]
async fn dispatch(engine: State<'_, Arc<Engine>>, method: String, mut params: Value) -> Answer {
    if !params.is_object()
        || !matches!(
            method.as_str(),
            "cases"
                | "demo"
                | "search"
                | "trace"
                | "evidence"
                | "import"
                | "export"
                | "cancel"
                | "rerun"
                | "continue"
                | "seal"
                | "restore"
                | "snapshots"
                | "audit"
                | "attest"
                | "diff"
                | "remove"
                | "transfer"
                | "compare"
                | "ask"
                | "scan"
                | "analyze"
                | "manifest"
                | "protect"
                | "unlock"
                | "lock"
                | "grant"
                | "revoke"
                | "members"
                | "note"
                | "notes"
                | "sign"
                | "verify"
                | "timeline"
                | "poll"
                | "unwatch"
                | "watch"
                | "jobs"
                | "control"
                | "models"
                | "counterfactual"
                | "save_replay"
                | "open_replay"
        )
    {
        return Err("INVALID_METHOD".into());
    }
    let engine = engine.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        // The renderer never grants itself access to a filesystem location.
        params.as_object_mut().unwrap().remove("path");
        if matches!(method.as_str(), "save_replay" | "open_replay") {
            return replay::dispatch(&method, &params);
        }
        if method == "unwatch" {
            let id = params["watch_id"].as_u64().ok_or("UNKNOWN_WATCH")?;
            engine.watches.lock().unwrap().remove(&id);
            return Ok(json!({"ok":true}));
        }
        if method == "lock" {
            let case_id = params["case_id"].as_str().ok_or("INVALID_CASE")?;
            engine
                .watches
                .lock()
                .unwrap()
                .retain(|_, item| item.0 != case_id);
        }
        if method == "poll" && !params["watch_id"].is_null() {
            let id = params["watch_id"].as_u64().ok_or("UNKNOWN_WATCH")?;
            let (case, kind, path) = engine
                .watches
                .lock()
                .unwrap()
                .get(&id)
                .cloned()
                .ok_or("UNKNOWN_WATCH")?;
            if params["case_id"] != case || params["kind"] != kind {
                return Err("UNKNOWN_WATCH".into());
            }
            params["path"] = json!(path);
            let mut answer = engine.request(&method, params)?;
            answer["watch_id"] = json!(id);
            return Ok(answer);
        }
        let pick = match method.as_str() {
            "import" | "poll" | "watch" => Some(
                rfd::FileDialog::new()
                    .add_filter(
                        "TraceGraph evidence",
                        &[
                            "jsonl", "json", "ndjson", "gz", "log", "evtx", "pcap", "cap", "tsv",
                        ],
                    )
                    .pick_file(),
            ),
            "restore" => Some(
                rfd::FileDialog::new()
                    .add_filter("TraceGraph archive", &["tgcase"])
                    .pick_file(),
            ),
            "sign" | "verify" | "export" | "seal" => Some(rfd::FileDialog::new().pick_folder()),
            _ => None,
        };
        if let Some(choice) = pick {
            let Some(path) = choice else {
                return Ok(json!({"cancelled":true}));
            };
            params["path"] = json!(path.to_str().ok_or("INVALID_PATH")?);
        }
        if method == "poll" {
            let case = params["case_id"].as_str().ok_or("INVALID_CASE")?.to_owned();
            let kind = params["kind"].as_str().ok_or("INVALID_SOURCE")?.to_owned();
            let path = params["path"].as_str().ok_or("INVALID_SOURCE")?.to_owned();
            let mut answer = engine.request(&method, params)?;
            let id = NEXT_ID.fetch_add(1, Ordering::Relaxed);
            let mut watches = engine.watches.lock().unwrap();
            if watches.len() >= 64 {
                return Err("TOO_MANY_WATCHES".into());
            }
            watches.insert(id, (case, kind, path));
            answer["watch_id"] = json!(id);
            return Ok(answer);
        }
        engine.request(&method, params)
    })
    .await
    .map_err(|_| "DISPATCH_FAILED".to_string())?
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            let root = app.path().app_data_dir()?.join("cases");
            app.manage(Arc::new(Engine::start(&root)?));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![dispatch])
        .run(tauri::generate_context!())
        .expect("TraceGraph could not start. Check the bundled engine.");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restart_packaged_engine() {
        let exe = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("binaries")
            .join(format!(
                "tracegraph-engine-{}{}",
                env!("TG_HOST"),
                std::env::consts::EXE_SUFFIX
            ));
        let tmp = std::env::temp_dir().join(format!(
            "tg-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&tmp).unwrap();
        let engine = Engine::with_binary(&tmp, &exe).unwrap();
        let mut q = engine.request("demo", json!({})).unwrap();
        q["max_hops"] = json!(7);
        let trace = engine.request("trace", q.clone()).unwrap();
        assert_eq!(trace["events"].as_array().unwrap().len(), 10);
        assert_eq!(trace["links"].as_array().unwrap().len(), 9);
        assert_eq!(
            engine.request("missing", json!({})),
            Err("INVALID_METHOD".into())
        );
        drop(engine);
        q["run_id"] = trace["run_id"].clone();
        let fresh = Engine::with_binary(&tmp, &exe).unwrap();
        assert_eq!(fresh.request("rerun", q).unwrap(), trace);
        drop(fresh);
        std::fs::remove_dir_all(&tmp).unwrap();
    }
}
