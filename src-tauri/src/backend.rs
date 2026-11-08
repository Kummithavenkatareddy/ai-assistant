use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

pub struct PythonBackendManager {
    child: Arc<Mutex<Option<Child>>>,
    port: u16,
    token: String,
    resource_dir: Option<PathBuf>,
}

impl PythonBackendManager {
    pub fn new(preferred_port: u16, token: String, resource_dir: Option<PathBuf>) -> Self {
        let port = Self::resolve_port(preferred_port);
        Self {
            child: Arc::new(Mutex::new(None)),
            port,
            token,
            resource_dir,
        }
    }

    pub fn port(&self) -> u16 {
        self.port
    }

    pub fn token(&self) -> &str {
        &self.token
    }

    fn resolve_port(preferred: u16) -> u16 {
        if Self::is_port_available(preferred) {
            return preferred;
        }
        // Bind to port 0 to let OS assign an ephemeral port
        if let Ok(listener) = TcpListener::bind("127.0.0.1:0") {
            if let Ok(addr) = listener.local_addr() {
                println!("[Tauri::Backend] Preferred port {} in use, rebound to ephemeral port {}", preferred, addr.port());
                return addr.port();
            }
        }
        preferred
    }

    fn is_port_available(port: u16) -> bool {
        TcpListener::bind(("127.0.0.1", port)).is_ok()
    }

    /// Finds the project root directory containing main.py.
    fn find_project_root() -> Option<PathBuf> {
        let mut curr = std::env::current_dir().ok()?;
        for _ in 0..6 {
            if curr.join("main.py").exists() {
                return Some(curr);
            }
            if let Some(parent) = curr.parent() {
                curr = parent.to_path_buf();
            } else {
                break;
            }
        }
        None
    }

    /// Checks if a path is a complete onedir distribution with its Python runtime DLL present.
    fn is_valid_onedir(exe: &PathBuf) -> bool {
        if !exe.exists() {
            return false;
        }
        if let Some(parent) = exe.parent() {
            parent.join("_internal").join("python314.dll").exists()
        } else {
            false
        }
    }

    /// Locates the backend executable or script.
    /// Returns: (CommandName/Path, Arguments, WorkingDirectory, is_standalone)
    fn resolve_backend_target(&self) -> (String, Vec<String>, Option<PathBuf>, bool) {
        // 1. Check for bundled sidecar in resource_dir if provided
        if let Some(res_dir) = &self.resource_dir {
            let onedir_exe = res_dir.join("sam-backend").join("sam-backend.exe");
            if Self::is_valid_onedir(&onedir_exe) {
                return (
                    onedir_exe.to_string_lossy().to_string(),
                    vec![],
                    onedir_exe.parent().map(|p| p.to_path_buf()),
                    true,
                );
            }
            let res_nested_exe = res_dir.join("binaries").join("sam-backend").join("sam-backend.exe");
            if Self::is_valid_onedir(&res_nested_exe) {
                return (
                    res_nested_exe.to_string_lossy().to_string(),
                    vec![],
                    res_nested_exe.parent().map(|p| p.to_path_buf()),
                    true,
                );
            }
        }

        // 2. Check next to the current running executable
        if let Ok(exe_path) = std::env::current_exe() {
            if let Some(exe_dir) = exe_path.parent() {
                let local_onedir = exe_dir.join("sam-backend").join("sam-backend.exe");
                if Self::is_valid_onedir(&local_onedir) {
                    return (
                        local_onedir.to_string_lossy().to_string(),
                        vec![],
                        local_onedir.parent().map(|p| p.to_path_buf()),
                        true,
                    );
                }
            }
        }

        // 3. Check src-tauri/binaries/sam-backend/sam-backend.exe
        if let Some(root) = Self::find_project_root() {
            let dev_onedir = root
                .join("src-tauri")
                .join("binaries")
                .join("sam-backend")
                .join("sam-backend.exe");
            if Self::is_valid_onedir(&dev_onedir) {
                return (
                    dev_onedir.to_string_lossy().to_string(),
                    vec![],
                    dev_onedir.parent().map(|p| p.to_path_buf()),
                    true,
                );
            }
        }

        // 4. Fallback to development mode: python main.py
        let python_cmd = if cfg!(windows) { "python" } else { "python3" };
        let root = Self::find_project_root();
        (
            python_cmd.to_string(),
            vec!["main.py".to_string()],
            root,
            false,
        )
    }

    /// Spawns the managed Python backend process in headless server mode.
    pub fn start(&self) -> Result<(), String> {
        let mut lock = self.child.lock().map_err(|e| e.to_string())?;
        if lock.is_some() {
            return Ok(()); // Already running
        }

        let (target, base_args, working_dir, is_standalone) = self.resolve_backend_target();
        println!("[Tauri::Backend] Spawning backend target: {} on port {}", target, self.port);

        let mut cmd = Command::new(&target);
        for arg in base_args {
            cmd.arg(arg);
        }

        cmd.arg("--server")
            .arg("--port")
            .arg(self.port.to_string())
            .arg("--headless")
            // Pass auth token securely via environment variable
            .env("SAM_AUTH_TOKEN", &self.token);

        if is_standalone {
            // In production standalone mode, configure user AppData paths
            if let Ok(local_app_data) = std::env::var("LOCALAPPDATA") {
                let sam_data = PathBuf::from(local_app_data).join("SAM");
                cmd.env("SAM_DATA_DIR", &sam_data);
                cmd.env("SAM_LOG_DIR", sam_data.join("logs"));
                cmd.env("SAM_CONFIG_DIR", sam_data.join("config"));
                cmd.env("SAM_DATABASE_PATH", sam_data.join("database").join("memory.db"));
                cmd.env("SAM_TRASH_DIR", sam_data.join(".sam_trash"));
            }
        }

        if let Some(dir) = working_dir {
            println!("[Tauri::Backend] Setting working directory to: {:?}", dir);
            cmd.current_dir(dir);
        }

        let child = cmd
            .spawn()
            .map_err(|e| format!("Failed to spawn backend process '{}': {}", target, e))?;

        *lock = Some(child);
        Ok(())
    }

    /// Polls loopback healthcheck until backend reports healthy or timeout is reached.
    pub async fn wait_for_ready(&self, timeout: Duration) -> Result<(), String> {
        let client = reqwest::Client::builder()
            .timeout(Duration::from_millis(500))
            .build()
            .map_err(|e| e.to_string())?;

        let url = format!("http://127.0.0.1:{}/health", self.port);
        let start = Instant::now();

        while start.elapsed() < timeout {
            if let Ok(res) = client.get(&url).send().await {
                if res.status().is_success() {
                    println!("[Tauri::Backend] Python backend confirmed healthy in {:?}", start.elapsed());
                    return Ok(());
                }
            }
            tokio::time::sleep(Duration::from_millis(300)).await;
        }

        Err(format!("Timed out waiting for Python backend health at {}", url))
    }

    /// Terminates the child process cleanly on desktop exit.
    pub fn stop(&self) {
        if let Ok(mut lock) = self.child.lock() {
            if let Some(mut child) = lock.take() {
                println!("[Tauri::Backend] Terminating Python child process (PID={})", child.id());
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

impl Drop for PythonBackendManager {
    fn drop(&mut self) {
        self.stop();
    }
}
