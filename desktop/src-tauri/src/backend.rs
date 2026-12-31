//! Managed SORA Core lifecycle.
//!
//! The desktop shell owns the Python core as a child process:
//! * a fresh random bearer token is generated per launch and passed by env;
//! * a free localhost port is chosen so multiple installs never collide;
//! * the process is supervised (restarted if it exits unexpectedly);
//! * the process tree is terminated when the shell exits.
//!
//! During development the core runs from the repository virtual environment.
//! Release builds look for the bundled `sora-core.exe` sidecar next to the
//! shell or in the Tauri resource directory. An already-running external core
//! can still be adopted by setting `SORA_API_BASE` and `SORA_API_TOKEN`.

use std::{
    env,
    fs::{self, OpenOptions},
    net::TcpListener,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    thread,
    time::Duration,
};

use serde::Serialize;
use uuid::Uuid;

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BackendConfig {
    pub api_base_url: String,
    pub token: String,
    /// True when this shell spawned and supervises the core.
    pub managed: bool,
    /// Set when the managed core could not be launched at all.
    pub startup_error: Option<String>,
}

#[derive(Clone, Debug)]
struct LaunchSpec {
    program: PathBuf,
    args: Vec<String>,
    cwd: PathBuf,
}

pub struct Backend {
    config: BackendConfig,
    child: Mutex<Option<Child>>,
    shutdown: AtomicBool,
    spec: Option<LaunchSpec>,
    port: Option<u16>,
    log_path: Option<PathBuf>,
}

impl Backend {
    /// Build the backend state, spawning the managed core when the shell was
    /// not handed an external one through the environment.
    pub fn start(resource_dir: Option<PathBuf>, exe_dir: Option<PathBuf>) -> Arc<Self> {
        if let (Ok(base), Ok(token)) = (env::var("SORA_API_BASE"), env::var("SORA_API_TOKEN")) {
            let base = base.trim().to_string();
            let token = token.trim().to_string();
            if !base.is_empty() && token.len() >= 8 {
                return Arc::new(Self {
                    config: BackendConfig {
                        api_base_url: base,
                        token,
                        managed: false,
                        startup_error: None,
                    },
                    child: Mutex::new(None),
                    shutdown: AtomicBool::new(false),
                    spec: None,
                    port: None,
                    log_path: None,
                });
            }
        }

        let port = env::var("SORA_PORT")
            .ok()
            .and_then(|value| value.parse::<u16>().ok())
            .filter(|value| *value >= 1024)
            .unwrap_or_else(find_free_port);
        let token = format!("{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple());
        let api_base_url = format!("http://127.0.0.1:{port}");
        let log_path = log_file_path();

        let Some(spec) = resolve_launch_spec(resource_dir.as_deref(), exe_dir.as_deref()) else {
            return Arc::new(Self {
                config: BackendConfig {
                    api_base_url,
                    token,
                    managed: true,
                    startup_error: Some(
                        "SORA Core runtime was not found. Reinstall SORA so its bundled core is available."
                            .to_string(),
                    ),
                },
                child: Mutex::new(None),
                shutdown: AtomicBool::new(false),
                spec: None,
                port: Some(port),
                log_path,
            });
        };

        let child = match spawn_backend(&spec, port, &token, log_path.as_deref()) {
            Ok(child) => Some(child),
            Err(error) => {
                append_log(log_path.as_deref(), &format!("initial spawn failed: {error}"));
                None
            }
        };

        Arc::new(Self {
            config: BackendConfig {
                api_base_url,
                token,
                managed: true,
                startup_error: None,
            },
            child: Mutex::new(child),
            shutdown: AtomicBool::new(false),
            spec: Some(spec),
            port: Some(port),
            log_path,
        })
    }

    pub fn config(&self) -> BackendConfig {
        self.config.clone()
    }

    /// Watch the child and restart it if it exits before the shell does.
    pub fn spawn_supervisor(self: &Arc<Self>) {
        let (Some(spec), Some(port)) = (self.spec.clone(), self.port) else {
            return;
        };
        let backend = Arc::clone(self);
        let token = self.config.token.clone();
        let log_path = self.log_path.clone();
        let _ = thread::Builder::new()
            .name("sora-core-supervisor".to_string())
            .spawn(move || loop {
                thread::sleep(Duration::from_millis(600));
                if backend.shutdown.load(Ordering::Relaxed) {
                    break;
                }

                let needs_restart = {
                    let mut guard = match backend.child.lock() {
                        Ok(guard) => guard,
                        Err(_) => break,
                    };
                    match guard.as_mut() {
                        Some(child) => match child.try_wait() {
                            Ok(Some(status)) => {
                                append_log(
                                    log_path.as_deref(),
                                    &format!("core exited unexpectedly ({status}); restarting"),
                                );
                                *guard = None;
                                true
                            }
                            Ok(None) => false,
                            Err(error) => {
                                append_log(
                                    log_path.as_deref(),
                                    &format!("core status check failed: {error}; restarting"),
                                );
                                *guard = None;
                                true
                            }
                        },
                        None => true,
                    }
                };

                if !needs_restart {
                    continue;
                }

                // Give shutdown a moment to win before spawning a replacement.
                thread::sleep(Duration::from_millis(700));
                if backend.shutdown.load(Ordering::Relaxed) {
                    break;
                }
                match spawn_backend(&spec, port, &token, log_path.as_deref()) {
                    Ok(child) => {
                        if let Ok(mut guard) = backend.child.lock() {
                            if backend.shutdown.load(Ordering::Relaxed) {
                                terminate(&mut { child });
                                break;
                            }
                            *guard = Some(child);
                        }
                    }
                    Err(error) => {
                        append_log(
                            log_path.as_deref(),
                            &format!("core restart failed: {error}"),
                        );
                    }
                }
            });
    }

    /// Stop supervising and terminate the child process tree. Idempotent.
    pub fn shutdown(&self) {
        if self.shutdown.swap(true, Ordering::SeqCst) {
            return;
        }
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut child) = guard.take() {
                terminate(&mut child);
            }
        }
    }
}

fn find_free_port() -> u16 {
    TcpListener::bind(("127.0.0.1", 0))
        .ok()
        .and_then(|listener| listener.local_addr().ok())
        .map(|address| address.port())
        .filter(|port| *port >= 1024)
        .unwrap_or(8765)
}

fn log_file_path() -> Option<PathBuf> {
    let base = env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .or_else(|| env::var_os("HOME").map(|home| PathBuf::from(home).join(".local").join("share")))?;
    let dir = base.join("SORA").join("logs");
    fs::create_dir_all(&dir).ok()?;
    Some(dir.join("core.log"))
}

fn append_log(path: Option<&Path>, message: &str) {
    let Some(path) = path else { return };
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        use std::io::Write;
        let _ = writeln!(file, "{message}");
    }
}

fn spawn_backend(
    spec: &LaunchSpec,
    port: u16,
    token: &str,
    log_path: Option<&Path>,
) -> std::io::Result<Child> {
    let mut command = Command::new(&spec.program);
    command
        .args(&spec.args)
        .current_dir(&spec.cwd)
        .env("SORA_API_TOKEN", token)
        .env("SORA_HOST", "127.0.0.1")
        .env("SORA_PORT", port.to_string())
        .stdin(Stdio::null());

    let log = log_path.and_then(|path| OpenOptions::new().create(true).append(true).open(path).ok());
    match (log, log_path) {
        (Some(file), _) => match file.try_clone() {
            Ok(stderr) => {
                command.stdout(Stdio::from(file)).stderr(Stdio::from(stderr));
            }
            Err(_) => {
                command.stdout(Stdio::null()).stderr(Stdio::null());
            }
        },
        (None, Some(path)) => match OpenOptions::new().create(true).append(true).open(path) {
            Ok(file) => match file.try_clone() {
                Ok(stderr) => {
                    command.stdout(Stdio::from(file)).stderr(Stdio::from(stderr));
                }
                Err(_) => {
                    command.stdout(Stdio::null()).stderr(Stdio::null());
                }
            },
            Err(_) => {
                command.stdout(Stdio::null()).stderr(Stdio::null());
            }
        },
        (None, None) => {
            command.stdout(Stdio::null()).stderr(Stdio::null());
        }
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    command.spawn()
}

fn terminate(child: &mut Child) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        // Kill the whole tree: a packaged one-file core is a bootloader with a
        // Python child, and `Child::kill` alone would orphan that child.
        let _ = Command::new("taskkill")
            .args(["/PID", &child.id().to_string(), "/T", "/F"])
            .creation_flags(CREATE_NO_WINDOW)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn resolve_launch_spec(resource_dir: Option<&Path>, exe_dir: Option<&Path>) -> Option<LaunchSpec> {
    // 1. Explicit override (useful for packagers and for smoke tests).
    if let Some(path) = env::var_os("SORA_CORE_PATH").map(PathBuf::from) {
        if path.is_file() {
            let cwd = path.parent().map(Path::to_path_buf).unwrap_or_default();
            let is_python = path
                .file_name()
                .and_then(|name| name.to_str())
                .map(|name| name.to_ascii_lowercase().starts_with("python"))
                .unwrap_or(false);
            let args = if is_python {
                vec!["-m".to_string(), "sora".to_string()]
            } else {
                Vec::new()
            };
            let cwd = if is_python {
                repo_backend_dir().unwrap_or(cwd)
            } else {
                cwd
            };
            return Some(LaunchSpec {
                program: path,
                args,
                cwd,
            });
        }
    }

    // 2. Bundled sidecar shipped next to the shell or in the resource folder.
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(dir) = resource_dir {
        candidates.push(dir.join("backend").join("sora-core.exe"));
        candidates.push(dir.join("sora-core.exe"));
    }
    if let Some(dir) = exe_dir {
        candidates.push(dir.join("backend").join("sora-core.exe"));
        candidates.push(dir.join("sora-core.exe"));
    }
    for candidate in candidates {
        if candidate.is_file() {
            let cwd = candidate.parent().map(Path::to_path_buf).unwrap_or_default();
            return Some(LaunchSpec {
                program: candidate,
                args: Vec::new(),
                cwd,
            });
        }
    }

    // 3. Development checkout: run `python -m sora` from the project venv.
    if let Some(backend_dir) = repo_backend_dir() {
        for relative in [".venv/Scripts/python.exe", ".venv/bin/python"] {
            let python = backend_dir.join(relative);
            if python.is_file() {
                return Some(LaunchSpec {
                    program: python,
                    args: vec!["-m".to_string(), "sora".to_string()],
                    cwd: backend_dir,
                });
            }
        }
    }

    None
}

fn repo_backend_dir() -> Option<PathBuf> {
    let manifest_dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let backend = manifest_dir.join("..").join("..").join("backend");
    let backend = fs::canonicalize(&backend).unwrap_or(backend);
    backend.is_dir().then_some(backend)
}
