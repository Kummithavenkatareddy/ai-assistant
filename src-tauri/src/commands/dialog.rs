use std::sync::Arc;
use tauri::{command, State};
use crate::backend::PythonBackendManager;

#[command]
pub fn ping() -> String {
    "PONG".to_string()
}

#[command]
pub fn get_backend_status(backend: State<Arc<PythonBackendManager>>) -> bool {
    backend.is_ready()
}

#[command]
pub fn get_backend_port(backend: State<Arc<PythonBackendManager>>) -> u16 {
    backend.port()
}

#[command]
pub fn get_session_token(backend: State<Arc<PythonBackendManager>>) -> String {
    backend.token().to_string()
}
