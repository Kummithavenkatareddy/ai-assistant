pub mod backend;
pub mod commands;

use backend::PythonBackendManager;
use std::sync::Arc;
use tauri::WindowEvent;

pub fn run() {
    let token = format!("sam_{}", uuid::Uuid::new_v4().simple());
    let backend = Arc::new(PythonBackendManager::new(8765, token, None));

    // Start backend immediately
    if let Err(e) = backend.start() {
        eprintln!("[Tauri] Warning: Failed to spawn Python backend: {}", e);
    }

    let backend_cleanup = backend.clone();

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_process::init())
        .manage(backend)
        .invoke_handler(tauri::generate_handler![
            commands::dialog::ping,
            commands::dialog::get_backend_status,
            commands::dialog::get_backend_port,
            commands::dialog::get_session_token
        ])
        .on_window_event(move |_window, event| {
            if let WindowEvent::Destroyed = event {
                println!("[Tauri] Window destroyed, cleaning up backend process.");
                backend_cleanup.stop();
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running SAM Tauri application");
}
