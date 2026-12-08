use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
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

    /// Resolves source-mode Python interpreter in debug builds (`SAM_PYTHON_EXE`, project virtualenv, then system PATH).
    #[cfg(debug_assertions)]
    fn resolve_dev_python(project_root: &Option<PathBuf>) -> String {
        if let Ok(explicit) = std::env::var("SAM_PYTHON_EXE") {
            let trimmed = explicit.trim();
            if !trimmed.is_empty() && PathBuf::from(trimmed).exists() {
                return trimmed.to_string();
            }
        }
        if let Some(root) = project_root {
            let candidates = if cfg!(windows) {
                vec![
                    root.join("agent").join("Scripts").join("python.exe"),
                    root.join(".venv").join("Scripts").join("python.exe"),
                    root.join("venv").join("Scripts").join("python.exe"),
                ]
            } else {
                vec![
                    root.join("agent").join("bin").join("python"),
                    root.join(".venv").join("bin").join("python"),
                    root.join("venv").join("bin").join("python"),
                ]
            };
            for cand in candidates {
                if cand.exists() {
                    return cand.to_string_lossy().to_string();
                }
            }
        }
        if cfg!(windows) { "python".to_string() } else { "python3".to_string() }
    }

    /// Checks actual loopback readiness (`child` alive or attached external dev backend responds HTTP 200 on `/health`).
    pub fn is_ready(&self) -> bool {
        if let Ok(mut lock) = self.child.lock() {
            if let Some(child) = lock.as_mut() {
                if let Ok(Some(_exit_status)) = child.try_wait() {
                    return false;
                }
            }
        }
        let addr: SocketAddr = format!("127.0.0.1:{}", self.port).parse().unwrap_or_else(|_| ([127, 0, 0, 1], self.port).into());
        let timeout = Duration::from_millis(500);
        let mut stream = match TcpStream::connect_timeout(&addr, timeout) {
            Ok(s) => s,
            Err(_) => return false,
        };
        let _ = stream.set_read_timeout(Some(timeout));
        let _ = stream.set_write_timeout(Some(timeout));
        let req = format!(
            "GET /health HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n",
            self.port
        );
        if stream.write_all(req.as_bytes()).is_err() {
            return false;
        }
        let mut buf = [0u8; 256];
        match stream.read(&mut buf) {
            Ok(n) if n > 0 => {
                let head = String::from_utf8_lossy(&buf[..n]);
                head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
            }
            _ => false,
        }
    }

    /// Locates the backend executable or script.
    /// Release builds strictly require a standalone bundled sidecar (`sam-backend.exe`).
    /// Debug/development builds may use bundled sidecar or launch source `main.py` via project virtualenv.
    fn resolve_backend_target(&self) -> Result<(String, Vec<String>, Option<PathBuf>, bool), String> {
        // 1. Check for bundled sidecar in resource_dir if provided
        if let Some(res_dir) = &self.resource_dir {
            let onedir_exe = res_dir.join("sam-backend").join("sam-backend.exe");
            if Self::is_valid_onedir(&onedir_exe) {
                return Ok((
                    onedir_exe.to_string_lossy().to_string(),
                    vec![],
                    onedir_exe.parent().map(|p| p.to_path_buf()),
                    true,
                ));
            }
            let res_nested_exe = res_dir.join("binaries").join("sam-backend").join("sam-backend.exe");
            if Self::is_valid_onedir(&res_nested_exe) {
                return Ok((
                    res_nested_exe.to_string_lossy().to_string(),
                    vec![],
                    res_nested_exe.parent().map(|p| p.to_path_buf()),
                    true,
                ));
            }
        }

        // 2. Check next to the current running executable
        if let Ok(exe_path) = std::env::current_exe() {
            if let Some(exe_dir) = exe_path.parent() {
                let local_onedir = exe_dir.join("sam-backend").join("sam-backend.exe");
                if Self::is_valid_onedir(&local_onedir) {
                    return Ok((
                        local_onedir.to_string_lossy().to_string(),
                        vec![],
                        local_onedir.parent().map(|p| p.to_path_buf()),
                        true,
                    ));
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
                return Ok((
                    dev_onedir.to_string_lossy().to_string(),
                    vec![],
                    dev_onedir.parent().map(|p| p.to_path_buf()),
                    true,
                ));
            }
        }

        // 4. Development source fallback only permitted in debug builds
        #[cfg(debug_assertions)]
        {
            let root = Self::find_project_root().ok_or_else(|| {
                "Source development mode cannot locate project root containing main.py".to_string()
            })?;
            let python_cmd = Self::resolve_dev_python(&Some(root.clone()));
            Ok((
                python_cmd,
                vec!["main.py".to_string()],
                Some(root),
                false,
            ))
        }

        #[cfg(not(debug_assertions))]
        {
            Err("Bundled production sidecar 'sam-backend/sam-backend.exe' is missing; refusing unsafe source fallback in release build.".to_string())
        }
    }

    /// Spawns the managed Python backend process in headless server mode (single-owner guarded).
    pub fn start(&self) -> Result<(), String> {
        if std::env::var("SAM_DISABLE_INTERNAL_BACKEND").ok().as_deref() == Some("1") {
            println!("[Tauri::Backend] External backend ownership requested via SAM_DISABLE_INTERNAL_BACKEND=1; not spawning second backend.");
            return Ok(());
        }

        let mut lock = self.child.lock().map_err(|e| e.to_string())?;
        if lock.is_some() {
            return Ok(()); // Already running
        }

        let (target, base_args, working_dir, is_standalone) = self.resolve_backend_target()?;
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
