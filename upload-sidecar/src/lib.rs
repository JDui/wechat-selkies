use std::{
    collections::{BTreeSet, HashMap},
    path::{Component, Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use axum::{
    body::{to_bytes, Body},
    extract::{Path as AxumPath, Query, Request, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post, put},
    Json, Router,
};
use base64::{Engine as _, engine::general_purpose::URL_SAFE_NO_PAD};
use bytes::Bytes;
use fs2::available_space;
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest as _, Sha256};
use tokio::{
    fs::{self, OpenOptions},
    io::{AsyncReadExt, AsyncSeekExt, AsyncWriteExt, SeekFrom},
    sync::{Mutex, RwLock, Semaphore},
};
use tracing::{error, info, warn};
use uuid::Uuid;

pub mod native;
pub mod local_link;
pub mod sleep;
pub mod download;
pub mod auth;
pub mod preferences;

type HmacSha256 = Hmac<Sha256>;

const SESSION_CACHE_IDLE: Duration = Duration::from_secs(60 * 60);
const COMPLETED_SESSION_RETENTION: Duration = Duration::from_secs(24 * 60 * 60);
const SESSION_DISK_CLEANUP_INTERVAL: Duration = Duration::from_secs(60 * 60);

struct CachedSession {
    record: Arc<Mutex<SessionRecord>>,
    last_access: Instant,
}

type SessionCache = RwLock<HashMap<Uuid, CachedSession>>;

#[derive(Clone, Debug)]
pub struct Config {
    pub listen: String,
    pub upload_root: PathBuf,
    pub state_path: PathBuf,
    pub chunk_size: usize,
    pub max_concurrency: usize,
    pub max_file_size: u64,
    pub min_free_bytes: u64,
    pub resume_enabled: bool,
    pub checksum_enabled: bool,
    pub allowed_subdirs: Vec<PathBuf>,
    pub download_cache_root: PathBuf,
    pub download_root: PathBuf,
    pub local_link_max_events: usize,
    pub local_link_allowed_schemes: Vec<String>,
}

impl Config {
    pub fn from_env() -> Result<Self, String> {
        let parse = |name: &str, default: &str| -> Result<u64, String> {
            std::env::var(name)
                .unwrap_or_else(|_| default.to_string())
                .parse::<u64>()
                .map_err(|_| format!("{name} must be an unsigned integer"))
        };
        let enabled = |name: &str, default: bool| {
            std::env::var(name)
                .ok()
                .map(|value| matches!(value.to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
                .unwrap_or(default)
        };
        let chunk_size = parse("SELKIES_UPLOAD_CHUNK_SIZE", "524288")? as usize;
        if !(64 * 1024..=64 * 1024 * 1024).contains(&chunk_size) {
            return Err("SELKIES_UPLOAD_CHUNK_SIZE must be between 64 KiB and 64 MiB".into());
        }
        let max_concurrency = parse("SELKIES_UPLOAD_MAX_CONCURRENCY", "3")? as usize;
        if !(1..=32).contains(&max_concurrency) {
            return Err("SELKIES_UPLOAD_MAX_CONCURRENCY must be between 1 and 32".into());
        }
        let allowed_subdirs = std::env::var("SELKIES_UPLOAD_ALLOWED_SUBDIRS")
            .unwrap_or_default()
            .split(',')
            .filter_map(|item| {
                let trimmed = item.trim();
                (!trimmed.is_empty()).then(|| PathBuf::from(trimmed))
            })
            .collect();
        let local_link_max_events = parse("LOCAL_LINK_BRIDGE_MAX_EVENTS", "256")? as usize;
        if !(16..=4096).contains(&local_link_max_events) {
            return Err("LOCAL_LINK_BRIDGE_MAX_EVENTS must be between 16 and 4096".into());
        }
        let local_link_allowed_schemes = std::env::var("LOCAL_LINK_BRIDGE_ALLOWED_SCHEMES")
            .unwrap_or_else(|_| "http,https,mailto".into())
            .split(',')
            .map(|item| item.trim().to_ascii_lowercase())
            .filter(|item| !item.is_empty())
            .collect::<Vec<_>>();
        if local_link_allowed_schemes.is_empty() {
            return Err("LOCAL_LINK_BRIDGE_ALLOWED_SCHEMES must not be empty".into());
        }
        Ok(Self {
            listen: std::env::var("SELKIES_UPLOAD_LISTEN")
                .unwrap_or_else(|_| "127.0.0.1:38084".into()),
            upload_root: PathBuf::from(
                std::env::var("SELKIES_UPLOAD_DIR")
                    .or_else(|_| std::env::var("FILE_MANAGER_PATH"))
                    .unwrap_or_else(|_| "/config/uploads".into()),
            ),
            state_path: PathBuf::from(
                std::env::var("SELKIES_SESSION_STATE_PATH")
                    .unwrap_or_else(|_| "/run/selkies-runtime/active-session.json".into()),
            ),
            chunk_size,
            max_concurrency,
            max_file_size: parse("SELKIES_UPLOAD_MAX_FILE_SIZE", "2147483648")?,
            min_free_bytes: parse("SELKIES_UPLOAD_MIN_FREE_BYTES", "268435456")?,
            resume_enabled: enabled("SELKIES_UPLOAD_RESUME_ENABLED", true),
            checksum_enabled: enabled("SELKIES_UPLOAD_CHECKSUM_ENABLED", true),
            allowed_subdirs,
            download_cache_root: PathBuf::from(
                std::env::var("SELKIES_DROP_CACHE").unwrap_or_else(|_| "/run/selkies-drop-cache".into()),
            ),
            download_root: PathBuf::from(
                std::env::var("SELKIES_DOWNLOAD_ROOT").unwrap_or_else(|_| "/config".into()),
            ),
            local_link_max_events,
            local_link_allowed_schemes,
        })
    }
}

#[derive(Clone)]
pub struct AppState {
    config: Arc<Config>,
    root: Arc<PathBuf>,
    sessions: Arc<SessionCache>,
    permits: Arc<Semaphore>,
    started_at: Instant,
    local_links: Arc<local_link::LocalLinkQueue>,
    sleep: Arc<sleep::SleepManager>,
    downloads: Option<Arc<download::DownloadManager>>,
    checksum_permits: Arc<Semaphore>,
    preferences: Arc<preferences::PreferencesStore>,
    auth: Arc<auth::AuthManager>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct SessionRecord {
    id: Uuid,
    file_name: String,
    size: u64,
    chunk_size: usize,
    uploaded_chunks: BTreeSet<u64>,
    uploaded_bytes: u64,
    checksum: Option<ChecksumRequest>,
    allow_overwrite: bool,
    session_id: String,
    session_epoch: u64,
    created_at: u64,
    completed: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ChecksumAlgorithm {
    Blake3,
    Sha256,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChecksumRequest {
    pub algorithm: ChecksumAlgorithm,
    pub value: String,
}

#[derive(Debug, Deserialize)]
pub struct CreateSessionRequest {
    pub file_name: String,
    pub size: u64,
    pub checksum: Option<ChecksumRequest>,
}

#[derive(Debug, Serialize)]
struct SessionResponse {
    id: Uuid,
    file_name: String,
    size: u64,
    chunk_size: usize,
    uploaded_bytes: u64,
    uploaded_chunks: Vec<u64>,
    completed: bool,
}

impl From<&SessionRecord> for SessionResponse {
    fn from(value: &SessionRecord) -> Self {
        Self {
            id: value.id,
            file_name: value.file_name.clone(),
            size: value.size,
            chunk_size: value.chunk_size,
            uploaded_bytes: value.uploaded_bytes,
            uploaded_chunks: value.uploaded_chunks.iter().copied().collect(),
            completed: value.completed,
        }
    }
}

#[derive(Debug, Serialize)]
struct ErrorBody {
    error: &'static str,
    message: String,
}

#[derive(Debug)]
pub struct ApiError {
    status: StatusCode,
    code: &'static str,
    message: String,
}

impl ApiError {
    fn new(status: StatusCode, code: &'static str, message: impl Into<String>) -> Self {
        Self { status, code, message: message.into() }
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        warn!(error_code = self.code, reason = %self.message, "upload request failed");
        (
            self.status,
            Json(ErrorBody { error: self.code, message: self.message }),
        )
            .into_response()
    }
}

#[derive(Debug, Serialize, Deserialize)]
struct TokenClaims {
    v: u8,
    sid: String,
    epoch: u64,
    iat: u64,
    exp: u64,
    root: String,
    max_file_size: u64,
    overwrite: bool,
}

#[derive(Debug, Deserialize)]
struct AuthState {
    session_id: String,
    session_epoch: u64,
    upload_signing_key: String,
}

pub async fn build_state(config: Config) -> Result<AppState, String> {
    fs::create_dir_all(&config.upload_root)
        .await
        .map_err(|error| format!("create upload root: {error}"))?;
    let canonical_root = fs::canonicalize(&config.upload_root)
        .await
        .map_err(|error| format!("canonicalize upload root: {error}"))?;
    fs::create_dir_all(canonical_root.join(".staging"))
        .await
        .map_err(|error| format!("create staging directory: {error}"))?;
    reject_symlink(&canonical_root.join(".staging")).await?;
    let local_link_max_events = config.local_link_max_events;
    let auth_config = auth::AuthConfig::from_env(
        config.state_path.clone(),
        config.upload_root.clone(),
        config.max_file_size,
        config.chunk_size,
        config.max_concurrency,
    );
    let auth = Arc::new(auth::AuthManager::new(auth_config));
    auth.initialize()?;
    let sleep = Arc::new(sleep::SleepManager::from_env());
    sleep.start_monitor();
    let download_config = download::DownloadConfig::from_env(
        config.state_path.clone(),
        config.download_cache_root.clone(),
        config.download_root.clone(),
    );
    let flag = |name: &str, default: bool| std::env::var(name).ok()
        .map(|value| matches!(value.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
        .unwrap_or(default);
    let transfers = std::env::var("SELKIES_FILE_TRANSFERS").unwrap_or_else(|_| "upload,download".into());
    let downloads = if flag("SELKIES_DROP_DOWNLOAD_ENABLED", true)
        && !flag("HARDEN_DESKTOP", false)
        && transfers.split(',').any(|item| item.trim() == "download")
    {
        match download::DownloadManager::new(download_config) {
            Ok(manager) => {
                let manager = Arc::new(manager);
                manager.start_cleanup();
                Some(manager)
            }
            Err(error) => {
                warn!(%error, "native downloads disabled: cache initialization failed");
                None
            }
        }
    } else { None };
    let preferences = Arc::new(preferences::PreferencesStore::from_env());
    let state = AppState {
        permits: Arc::new(Semaphore::new(config.max_concurrency)),
        config: Arc::new(config),
        root: Arc::new(canonical_root),
        sessions: Arc::new(RwLock::new(HashMap::new())),
        started_at: Instant::now(),
        local_links: Arc::new(local_link::LocalLinkQueue::new(local_link_max_events)),
        sleep,
        downloads,
        checksum_permits: Arc::new(Semaphore::new(1)),
        preferences,
        auth,
    };
    start_session_cleanup(&state);
    Ok(state)
}

fn start_session_cleanup(state: &AppState) {
    let sessions = Arc::downgrade(&state.sessions);
    let root = state.root.clone();
    let resume_enabled = state.config.resume_enabled;
    tokio::spawn(async move {
        let period = Duration::from_secs(60);
        let mut interval = tokio::time::interval_at(
            tokio::time::Instant::now() + period,
            period,
        );
        interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut last_disk_cleanup: Option<Instant> = None;
        loop {
            interval.tick().await;
            let Some(sessions) = sessions.upgrade() else { break; };
            prune_session_cache(&sessions, resume_enabled).await;
            if last_disk_cleanup.is_none_or(|last| last.elapsed() >= SESSION_DISK_CLEANUP_INTERVAL) {
                if let Err(error) = cleanup_completed_sessions(&sessions, &root).await {
                    warn!(%error, "failed to clean completed upload sessions");
                }
                last_disk_cleanup = Some(Instant::now());
            }
        }
    });
}

async fn prune_session_cache(sessions: &SessionCache, resume_enabled: bool) {
    sessions.write().await.retain(|_, cached| {
        if cached.last_access.elapsed() < SESSION_CACHE_IDLE || Arc::strong_count(&cached.record) > 1 {
            return true;
        }
        let Ok(record) = cached.record.try_lock() else { return true; };
        // Unfinished sessions must remain available when disk resumption is disabled.
        !resume_enabled && (!record.completed || cached.last_access.elapsed() < COMPLETED_SESSION_RETENTION)
    });
}

async fn cleanup_completed_sessions(sessions: &SessionCache, root: &Path) -> std::io::Result<()> {
    let staging = root.join(".staging");
    let mut entries = fs::read_dir(&staging).await?;
    let mut completed_removed = 0_u64;
    let mut temporary_removed = 0_u64;
    while let Some(entry) = entries.next_entry().await? {
        match cleanup_staging_entry(sessions, &staging, entry).await? {
            Some(true) => temporary_removed += 1,
            Some(false) => completed_removed += 1,
            None => {}
        }
    }
    if completed_removed != 0 || temporary_removed != 0 {
        info!(completed_removed, temporary_removed, "expired upload staging records cleaned");
    }
    Ok(())
}

async fn cleanup_staging_entry(
    sessions: &SessionCache,
    staging: &Path,
    entry: fs::DirEntry,
) -> std::io::Result<Option<bool>> {
    let name = entry.file_name();
    let Some(name) = name.to_str() else { return Ok(None); };
    let (id, temporary) = if let Some(id) = name.strip_suffix(".json.tmp") {
        (id, true)
    } else if let Some(id) = name.strip_suffix(".json") {
        (id, false)
    } else {
        return Ok(None);
    };
    let Ok(id) = Uuid::parse_str(id) else { return Ok(None); };
    let metadata = match fs::metadata(entry.path()).await {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error),
    };
    let modified = metadata.modified()?;
    if !metadata.is_file()
        || modified.elapsed().unwrap_or(Duration::ZERO) < COMPLETED_SESSION_RETENTION
    {
        return Ok(None);
    }
    // Read old metadata before taking the global cache lock, including unfinished uploads.
    if !temporary {
        let data = match fs::read(entry.path()).await {
            Ok(data) => data,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error),
        };
        let Ok(record) = serde_json::from_slice::<SessionRecord>(&data) else { return Ok(None); };
        if record.id != id || !record.completed {
            return Ok(None);
        }
    }
    let mut cache = sessions.write().await;
    if cache.get(&id).is_some_and(|cached| Arc::strong_count(&cached.record) > 1) {
        return Ok(None);
    }
    // A persist/rename may have replaced the candidate while its metadata was read.
    let current = match fs::metadata(entry.path()).await {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error),
    };
    if !current.is_file() || current.modified()? != modified || current.len() != metadata.len() {
        return Ok(None);
    }
    if !temporary {
        remove_staging_file(&staging.join(format!("{id}.part"))).await?;
        remove_staging_file(&staging.join(format!("{id}.json.tmp"))).await?;
    }
    remove_staging_file(&entry.path()).await?;
    if !temporary {
        cache.remove(&id);
    }
    Ok(Some(temporary))
}

async fn remove_staging_file(path: &Path) -> std::io::Result<()> {
    match fs::remove_file(path).await {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

pub fn router(state: AppState) -> Router {
    Router::new()
        .route("/health", get(health))
        .route("/auth/check", get(auth_check))
        .route("/auth/pin", post(auth_pin))
        .route("/auth/logout", post(auth_logout))
        .route("/auth/session", get(auth_session))
        .route("/auth/upload-token", post(auth_upload_token))
        .route("/local-link/push", post(local_link_push))
        .route("/local-link/pull", get(local_link_pull))
        .route("/local-link/health", get(local_link_health))
        .route("/sleep/health", get(sleep_status))
        .route("/sleep/status", get(sleep_status))
        .route("/sleep/activity", post(sleep_activity))
        .route("/sleep/wake", post(sleep_wake))
        .route("/sleep/sleep", post(sleep_manual))
        .route("/preferences", get(preferences_get).post(preferences_update))
        .route("/native-download/jobs", post(download_create))
        .route("/native-download/state", get(download_state))
        .route("/native-download/file/{id}", get(download_stream))
        .route("/upload-api/v1/sessions", post(create_session))
        .route(
            "/upload-api/v1/sessions/{id}",
            get(get_session).delete(delete_session),
        )
        .route(
            "/upload-api/v1/sessions/{id}/chunks/{index}",
            put(put_chunk),
        )
        .route(
            "/upload-api/v1/sessions/{id}/complete",
            post(complete_session),
        )
        .with_state(state)
}

async fn auth_check(State(state): State<AppState>, headers: HeaderMap) -> StatusCode {
    if !state.auth.password_enabled() { return StatusCode::NO_CONTENT; }
    if state.sleep.is_sleeping() { return StatusCode::UNAUTHORIZED; }
    let cookie = headers.get("cookie").and_then(|value| value.to_str().ok());
    let original_uri = headers.get("x-original-uri").and_then(|value| value.to_str().ok());
    if state.auth.is_valid_request(cookie, None, original_uri) { StatusCode::NO_CONTENT } else { StatusCode::UNAUTHORIZED }
}

async fn auth_pin(State(state): State<AppState>, headers: HeaderMap) -> Result<Response, ApiError> {
    if !state.auth.password_enabled() { return Ok(StatusCode::NO_CONTENT.into_response()); }
    let pin = headers.get("x-pin").and_then(|value| value.to_str().ok()).unwrap_or("");
    if !state.auth.verify_pin(pin) { return Ok(StatusCode::UNAUTHORIZED.into_response()); }
    if state.sleep.is_sleeping() {
        let manager = state.sleep.clone();
        let woke = tokio::task::spawn_blocking(move || manager.leave_sleep("pin")).await.map_err(internal_error)?;
        if !woke { return Err(ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "wakeup_failed", "container wakeup failed")); }
    }
    let (token, session) = state.auth.new_session().map_err(|error| ApiError::new(StatusCode::INTERNAL_SERVER_ERROR, "session_create_failed", error))?;
    let body = Json(serde_json::json!({ "ok": true, "session_id": session.get("session_id").cloned().unwrap_or(Value::Null), "session_epoch": session.get("session_epoch").cloned().unwrap_or(Value::Null) }));
    let mut response = body.into_response();
    let cookie = state.auth.cookie_header(&token, false);
    let value = axum::http::HeaderValue::from_str(&cookie).map_err(internal_error)?;
    response.headers_mut().insert(axum::http::header::SET_COOKIE, value);
    Ok(response)
}

async fn auth_logout(State(state): State<AppState>, headers: HeaderMap) -> Result<Response, ApiError> {
    let cookie = headers.get("cookie").and_then(|value| value.to_str().ok());
    state.auth.logout(cookie).map_err(|error| ApiError::new(StatusCode::INTERNAL_SERVER_ERROR, "logout_failed", error))?;
    let mut response = StatusCode::NO_CONTENT.into_response();
    let value = axum::http::HeaderValue::from_str(&state.auth.cookie_header("", true)).map_err(internal_error)?;
    response.headers_mut().insert(axum::http::header::SET_COOKIE, value);
    Ok(response)
}

async fn auth_session(State(state): State<AppState>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    if !state.auth.password_enabled() { return Ok(Json(serde_json::json!({ "ok": true, "enabled": false }))); }
    let cookie = headers.get("cookie").and_then(|value| value.to_str().ok());
    let original_uri = headers.get("x-original-uri").and_then(|value| value.to_str().ok());
    if !state.auth.is_valid_request(cookie, None, original_uri) { return Err(ApiError::new(StatusCode::UNAUTHORIZED, "session-expired", "session expired")); }
    let mut payload = state.auth.session_payload();
    if let Some(object) = payload.as_object_mut() { object.insert("sleeping".into(), serde_json::json!(state.sleep.is_sleeping())); }
    Ok(Json(payload))
}

async fn auth_upload_token(State(state): State<AppState>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let cookie = headers.get("cookie").and_then(|value| value.to_str().ok());
    let original_uri = headers.get("x-original-uri").and_then(|value| value.to_str().ok());
    if !state.auth.is_valid_request(cookie, None, original_uri) { return Err(ApiError::new(StatusCode::UNAUTHORIZED, "stale_session", "session expired")); }
    state.auth.upload_token().map(Json).map_err(|error| {
        let (status, code) = match error.as_str() { "disabled" => (StatusCode::SERVICE_UNAVAILABLE, "upload-disabled"), "session-expired" => (StatusCode::UNAUTHORIZED, "session-expired"), _ => (StatusCode::INTERNAL_SERVER_ERROR, "upload-token-failed") };
        ApiError::new(status, code, error)
    })
}

async fn health(State(state): State<AppState>) -> impl IntoResponse {
    Json(serde_json::json!({
        "ok": true,
        "uptime_seconds": state.started_at.elapsed().as_secs(),
        "chunk_size": state.config.chunk_size,
        "max_concurrency": state.config.max_concurrency,
    }))
}

#[derive(Debug, Deserialize)]
struct LocalLinkPushRequest {
    url: String,
    source: Option<String>,
}

#[derive(Debug, Deserialize)]
struct LocalLinkPullQuery {
    since: Option<u64>,
    wait: Option<u8>,
}

async fn local_link_push(
    State(state): State<AppState>,
    Json(request): Json<LocalLinkPushRequest>,
) -> Result<Json<serde_json::Value>, ApiError> {
    let url = local_link::validate_url(&request.url, &state.config.local_link_allowed_schemes)
        .map_err(|_| ApiError::new(StatusCode::BAD_REQUEST, "invalid_url", "invalid URL or scheme"))?;
    let source = request.source.unwrap_or_else(|| "xdg-open".into());
    let source = source.chars().filter(|ch| !ch.is_control()).take(64).collect::<String>();
    let id = state.local_links.push(url, source);
    Ok(Json(serde_json::json!({ "ok": true, "id": id })))
}

async fn local_link_pull(
    State(state): State<AppState>,
    Query(query): Query<LocalLinkPullQuery>,
) -> Json<serde_json::Value> {
    let since = query.since.unwrap_or(0);
    let waited = query.wait == Some(1);
    if waited {
        state
            .local_links
            .wait_for_change(since, Duration::from_secs(12))
            .await;
    }
    let (events, latest_id) = state.local_links.pull(since);
    Json(serde_json::json!({
        "ok": true,
        "events": events,
        "waited": waited,
        "latest_id": latest_id,
    }))
}

async fn local_link_health() -> Json<serde_json::Value> {
    Json(serde_json::json!({ "ok": true }))
}

async fn preferences_get(
    State(state): State<AppState>,
) -> Result<Json<serde_json::Value>, ApiError> {
    let store = state.preferences.clone();
    let preferences = tokio::task::spawn_blocking(move || store.read())
        .await
        .map_err(internal_error)?
        .map_err(|error| ApiError::new(
            StatusCode::INTERNAL_SERVER_ERROR,
            "preferences_read_failed",
            error.to_string(),
        ))?;
    Ok(Json(serde_json::json!({ "ok": true, "preferences": preferences })))
}

async fn preferences_update(
    State(state): State<AppState>,
    Json(patch): Json<serde_json::Value>,
) -> Result<Json<serde_json::Value>, ApiError> {
    let store = state.preferences.clone();
    let preferences = tokio::task::spawn_blocking(move || store.update(patch))
        .await
        .map_err(internal_error)?
        .map_err(|error| {
            let status = if matches!(&error, preferences::PreferencesError::Invalid(_)) {
                StatusCode::BAD_REQUEST
            } else {
                StatusCode::INTERNAL_SERVER_ERROR
            };
            ApiError::new(status, "preferences_update_failed", error.to_string())
        })?;
    Ok(Json(serde_json::json!({ "ok": true, "preferences": preferences })))
}

async fn sleep_status(State(state): State<AppState>) -> Result<Json<serde_json::Value>, ApiError> {
    let manager = state.sleep.clone();
    let payload = tokio::task::spawn_blocking(move || manager.status_payload())
        .await
        .map_err(internal_error)?;
    Ok(Json(payload))
}

async fn sleep_activity(State(state): State<AppState>) -> Result<Json<serde_json::Value>, ApiError> {
    let manager = state.sleep.clone();
    let payload = tokio::task::spawn_blocking(move || manager.record_activity())
        .await
        .map_err(internal_error)?;
    Ok(Json(payload))
}

async fn sleep_wake(State(state): State<AppState>) -> Result<Json<serde_json::Value>, ApiError> {
    let manager = state.sleep.clone();
    let wake_manager = manager.clone();
    let ok = tokio::task::spawn_blocking(move || wake_manager.leave_sleep("pin"))
        .await
        .map_err(internal_error)?;
    let sleeping = manager.is_sleeping();
    if !ok || sleeping {
        return Err(ApiError::new(
            StatusCode::SERVICE_UNAVAILABLE,
            "wakeup_failed",
            "container did not leave sleep state",
        ));
    }
    Ok(Json(serde_json::json!({ "ok": true, "sleeping": false })))
}

async fn sleep_manual(State(state): State<AppState>) -> Result<Json<serde_json::Value>, ApiError> {
    let manager = state.sleep.clone();
    let ok = tokio::task::spawn_blocking(move || manager.enter_sleep("manual"))
        .await
        .map_err(internal_error)?;
    if !ok {
        return Err(ApiError::new(
            StatusCode::SERVICE_UNAVAILABLE,
            "sleep_disabled",
            "container sleep is disabled",
        ));
    }
    Ok(Json(serde_json::json!({ "ok": true })))
}


#[derive(Debug, Deserialize)]
struct DownloadCreateRequest {
    source: String,
    session_id: String,
    session_epoch: u64,
    client: String,
}

#[derive(Debug, Deserialize)]
struct DownloadStateQuery {
    sid: String,
    epoch: u64,
    client: String,
}

#[derive(Debug, Deserialize)]
struct DownloadStreamQuery {
    token: String,
}

struct DownloadLease {
    manager: Arc<download::DownloadManager>,
    id: String,
    token: String,
    session_id: String,
    session_epoch: u64,
    complete: bool,
}

impl Drop for DownloadLease {
    fn drop(&mut self) {
        self.manager.finish_file(
            &self.id, &self.token, &self.session_id, self.session_epoch, self.complete,
        );
    }
}

struct DownloadStreamState {
    file: tokio::fs::File,
    lease: DownloadLease,
    remaining: u64,
    _permit: tokio::sync::OwnedSemaphorePermit,
}

fn content_disposition_name(name: &str) -> String {
    let clean = name.chars()
        .filter(|character| !character.is_control() && *character != '/' && *character != '\\')
        .take(180)
        .collect::<String>();
    let clean = if clean.is_empty() { "download" } else { &clean };
    let encoded = clean.as_bytes().iter().map(|byte| {
        if byte.is_ascii_alphanumeric() || matches!(*byte, b'-' | b'.' | b'_' | b'~') {
            (*byte as char).to_string()
        } else {
            format!("%{byte:02X}")
        }
    }).collect::<String>();
    format!("attachment; filename=\"download\"; filename*=UTF-8''{encoded}")
}

async fn download_create(
    State(state): State<AppState>,
    Json(request): Json<DownloadCreateRequest>,
) -> Result<(StatusCode, Json<download::DownloadJobStatus>), ApiError> {
    let manager = state.downloads.as_ref().ok_or_else(download_disabled)?;
    let result = manager.create_job(
        request.source,
        request.session_id,
        request.session_epoch,
        request.client,
    ).await;
    match result {
        Ok(job) => Ok((StatusCode::ACCEPTED, Json(job))),
        Err(error) => {
            let (status, code) = match error.as_str() {
                "already-preparing" => (StatusCode::CONFLICT, "already-preparing"),
                "queue-full" => (StatusCode::CONFLICT, "queue-full"),
                "session-expired" => (StatusCode::UNAUTHORIZED, "session-expired"),
                "invalid-client" => (StatusCode::BAD_REQUEST, "invalid-client"),
                "source-outside-allowed-roots" => (StatusCode::FORBIDDEN, "source-outside-allowed-roots"),
                "source-missing" => (StatusCode::NOT_FOUND, "source-missing"),
                "permission-denied" => (StatusCode::FORBIDDEN, "permission-denied"),
                "size-limit" => (StatusCode::PAYLOAD_TOO_LARGE, "size-limit"),
                "insufficient-space" => (StatusCode::INSUFFICIENT_STORAGE, "insufficient-space"),
                "source-changed" => (StatusCode::CONFLICT, "source-changed"),
                "regular-file-required" => (StatusCode::BAD_REQUEST, "regular-file-required"),
                _ => (StatusCode::INTERNAL_SERVER_ERROR, "io-error"),
            };
            Err(ApiError::new(status, code, &error))
        }
    }
}

async fn download_state(
    State(state): State<AppState>,
    Query(query): Query<DownloadStateQuery>,
) -> Result<Json<download::DownloadStatus>, ApiError> {
    let manager = state.downloads.as_ref().ok_or_else(download_disabled)?;
    Ok(Json(manager.status(&query.sid, query.epoch, &query.client)))
}

fn download_disabled() -> ApiError {
    ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "disabled", "native download unavailable")
}

async fn download_stream(
    State(state): State<AppState>,
    method: axum::http::Method,
    headers: HeaderMap,
    AxumPath(id): AxumPath<String>,
    Query(query): Query<DownloadStreamQuery>,
) -> Result<Response, ApiError> {
    // Axum's GET router also handles HEAD. HEAD must not reserve a one-time token.
    if method != axum::http::Method::GET {
        return Err(ApiError::new(StatusCode::METHOD_NOT_ALLOWED, "method-not-allowed", "GET required"));
    }
    let cookie = headers.get("cookie").and_then(|value| value.to_str().ok());
    let original_uri = headers.get("x-original-uri").and_then(|value| value.to_str().ok());
    if state.sleep.is_sleeping() || !state.auth.is_valid_request(cookie, None, original_uri) {
        return Err(ApiError::new(StatusCode::UNAUTHORIZED, "session-expired", "session expired"));
    }
    let manager = state.downloads.as_ref().ok_or_else(download_disabled)?.clone();
    let (session_id, session_epoch) = manager.current_identity()
        .map_err(|error| ApiError::new(StatusCode::UNAUTHORIZED, "session-expired", error))?;
    let info = manager.verify_file(&id, &query.token, &session_id, session_epoch)
        .map_err(|error| ApiError::new(StatusCode::GONE, "download-expired", error))?;
    // Install the guard before any await so cancellation cannot strand the job.
    let lease = DownloadLease {
        manager: manager.clone(), id, token: query.token, session_id, session_epoch,
        complete: false,
    };
    // Only verified jobs can wait for a slot, and each job has one active lease.
    let permit = manager.stream_permit().await
        .map_err(|error| ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "download-busy", error))?;
    if !manager.session_matches(&lease.session_id, lease.session_epoch) {
        return Err(ApiError::new(StatusCode::UNAUTHORIZED, "session-expired", "session expired"));
    }
    let path = manager.cache_file(&lease.id)
        .map_err(|error| ApiError::new(StatusCode::GONE, "download-expired", error))?;
    let file = tokio::fs::File::open(path).await.map_err(internal_error)?;
    let stream_state = DownloadStreamState { file, lease, remaining: info.size, _permit: permit };
    let stream = futures_util::stream::try_unfold(stream_state, |mut stream_state| async move {
        if stream_state.remaining == 0 {
            stream_state.lease.complete = true;
            return Ok::<_, std::io::Error>(None);
        }
        let manager = stream_state.lease.manager.clone();
        let sid = stream_state.lease.session_id.clone();
        let epoch = stream_state.lease.session_epoch;
        let valid = tokio::task::spawn_blocking(move || manager.session_matches(&sid, epoch))
            .await.map_err(std::io::Error::other)?;
        if !valid {
            return Err(std::io::Error::new(std::io::ErrorKind::PermissionDenied, "session changed"));
        }
        let mut buffer = vec![0_u8; stream_state.remaining.min(1024 * 1024) as usize];
        let count = stream_state.file.read(&mut buffer).await?;
        if count == 0 {
            return Err(std::io::Error::new(std::io::ErrorKind::UnexpectedEof, "download cache truncated"));
        }
        buffer.truncate(count);
        stream_state.remaining -= count as u64;
        // A Content-Length response may not be polled again after its final chunk.
        stream_state.lease.complete = stream_state.remaining == 0;
        Ok(Some((Bytes::from(buffer), stream_state)))
    });
    Response::builder()
        .status(StatusCode::OK)
        .header("Content-Type", "application/octet-stream")
        .header("Content-Disposition", content_disposition_name(&info.name))
        .header("Content-Length", info.size.to_string())
        .header("Cache-Control", "no-store")
        .header("X-Content-Type-Options", "nosniff")
        .body(Body::from_stream(stream))
        .map_err(internal_error)
}

async fn create_session(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<CreateSessionRequest>,
) -> Result<(StatusCode, Json<SessionResponse>), ApiError> {
    let claims = authenticate(&state, &headers).await?;
    let relative = validate_relative_path(&request.file_name, &state.config.allowed_subdirs)?;
    if request.size == 0 || request.size > state.config.max_file_size || request.size > claims.max_file_size {
        return Err(ApiError::new(
            StatusCode::PAYLOAD_TOO_LARGE,
            "file_too_large",
            "file size exceeds the configured or token limit",
        ));
    }
    if request.checksum.is_some() && !state.config.checksum_enabled {
        return Err(ApiError::new(
            StatusCode::BAD_REQUEST,
            "checksum_disabled",
            "checksum verification is disabled",
        ));
    }
    ensure_target_safe(&state, &relative, false).await?;
    let free = available_space(state.root.as_path()).map_err(internal_error)?;
    if free < request.size.saturating_add(state.config.min_free_bytes) {
        return Err(ApiError::new(
            StatusCode::INSUFFICIENT_STORAGE,
            "insufficient_storage",
            format!("not enough free space for {} bytes", request.size),
        ));
    }
    let record = SessionRecord {
        id: Uuid::new_v4(),
        file_name: relative.to_string_lossy().replace('\\', "/"),
        size: request.size,
        chunk_size: state.config.chunk_size,
        uploaded_chunks: BTreeSet::new(),
        uploaded_bytes: 0,
        checksum: request.checksum,
        allow_overwrite: claims.overwrite,
        session_id: claims.sid,
        session_epoch: claims.epoch,
        created_at: now_seconds(),
        completed: false,
    };
    persist_record(&state, &record).await?;
    if let Err(error) = OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(part_path(&state, record.id))
        .await
    {
        if let Err(cleanup_error) = remove_staging_file(&metadata_path(&state, record.id)).await {
            warn!(task_id = %record.id, %cleanup_error, "failed to roll back upload metadata");
        }
        return Err(internal_error(error));
    }
    let response = SessionResponse::from(&record);
    state
        .sessions
        .write()
        .await
        .insert(record.id, CachedSession {
            record: Arc::new(Mutex::new(record.clone())),
            last_access: Instant::now(),
        });
    info!(
        task_id = %record.id,
        file_name = %record.file_name,
        file_size = record.size,
        "upload session created"
    );
    Ok((StatusCode::CREATED, Json(response)))
}

async fn get_session(
    State(state): State<AppState>,
    headers: HeaderMap,
    AxumPath(id): AxumPath<Uuid>,
) -> Result<Json<SessionResponse>, ApiError> {
    let claims = authenticate(&state, &headers).await?;
    let session = load_session(&state, id).await?;
    let record = session.lock().await;
    authorize_record(&record, &claims)?;
    Ok(Json(SessionResponse::from(&*record)))
}

async fn put_chunk(
    State(state): State<AppState>,
    headers: HeaderMap,
    AxumPath((id, index)): AxumPath<(Uuid, u64)>,
    request: Request,
) -> Result<Json<SessionResponse>, ApiError> {
    let claims = authenticate(&state, &headers).await?;
    let permit = state.permits.clone().try_acquire_owned()
        .map_err(|_| ApiError::new(StatusCode::TOO_MANY_REQUESTS, "upload-busy", "upload workers busy; retry"))?;
    let body = tokio::time::timeout(Duration::from_secs(60), to_bytes(request.into_body(), state.config.chunk_size))
        .await
        .map_err(|_| ApiError::new(StatusCode::REQUEST_TIMEOUT, "upload-timeout", "upload chunk timed out"))?
        .map_err(|_| {
            ApiError::new(
                StatusCode::PAYLOAD_TOO_LARGE,
                "chunk_too_large",
                "chunk exceeds configured chunk size",
            )
        })?;
    let session = load_session(&state, id).await?;
    let mut record = session.lock().await;
    authorize_record(&record, &claims)?;
    if record.completed {
        return Err(ApiError::new(StatusCode::CONFLICT, "already_completed", "session is complete"));
    }
    let offset = index
        .checked_mul(record.chunk_size as u64)
        .ok_or_else(|| ApiError::new(StatusCode::BAD_REQUEST, "invalid_chunk", "chunk offset overflow"))?;
    if offset >= record.size {
        return Err(ApiError::new(StatusCode::BAD_REQUEST, "invalid_chunk", "chunk index is out of range"));
    }
    let expected = usize::try_from((record.size - offset).min(record.chunk_size as u64))
        .map_err(internal_error)?;
    if body.len() != expected {
        return Err(ApiError::new(
            StatusCode::BAD_REQUEST,
            "invalid_chunk_size",
            format!("expected {expected} bytes, received {}", body.len()),
        ));
    }
    if record.uploaded_chunks.contains(&index) {
        drop(permit);
        return Ok(Json(SessionResponse::from(&*record)));
    }
    let started = Instant::now();
    let mut file = OpenOptions::new()
        .write(true)
        .open(part_path(&state, id))
        .await
        .map_err(internal_error)?;
    file.seek(SeekFrom::Start(offset)).await.map_err(internal_error)?;
    file.write_all(&body).await.map_err(internal_error)?;
    file.flush().await.map_err(internal_error)?;
    let write_ms = started.elapsed().as_secs_f64() * 1000.0;
    record.uploaded_chunks.insert(index);
    record.uploaded_bytes = record.uploaded_bytes.saturating_add(body.len() as u64);
    persist_record(&state, &record).await?;
    if write_ms >= 50.0 {
        warn!(
            task_id = %record.id,
            file_name = %record.file_name,
            chunk_index = index,
            chunk_bytes = body.len(),
            write_ms,
            "slow upload chunk write"
        );
    }
    drop(permit);
    Ok(Json(SessionResponse::from(&*record)))
}

async fn complete_session(
    State(state): State<AppState>,
    headers: HeaderMap,
    AxumPath(id): AxumPath<Uuid>,
) -> Result<Json<SessionResponse>, ApiError> {
    let claims = authenticate(&state, &headers).await?;
    let session = load_session(&state, id).await?;
    let mut record = session.lock().await;
    authorize_record(&record, &claims)?;
    if record.completed {
        return Ok(Json(SessionResponse::from(&*record)));
    }
    let expected_chunks = record.size.div_ceil(record.chunk_size as u64);
    if record.uploaded_chunks.len() as u64 != expected_chunks || record.uploaded_bytes != record.size {
        return Err(ApiError::new(
            StatusCode::CONFLICT,
            "upload_incomplete",
            format!("received {} of {} bytes", record.uploaded_bytes, record.size),
        ));
    }
    let source = part_path(&state, id);
    let metadata = fs::metadata(&source).await.map_err(internal_error)?;
    if metadata.len() != record.size {
        return Err(ApiError::new(
            StatusCode::CONFLICT,
            "size_mismatch",
            format!("expected {} bytes, staged file has {}", record.size, metadata.len()),
        ));
    }
    if let Some(checksum) = &record.checksum {
        let permit = state.checksum_permits.clone().acquire_owned().await.map_err(internal_error)?;
        verify_checksum(source.clone(), checksum.clone(), permit).await?;
    }
    let relative = validate_relative_path(&record.file_name, &state.config.allowed_subdirs)?;
    let destination = ensure_target_safe(&state, &relative, true).await?;
    if fs::try_exists(&destination).await.map_err(internal_error)? && !record.allow_overwrite {
        return Err(ApiError::new(
            StatusCode::CONFLICT,
            "target_exists",
            "target already exists and overwrite is not allowed",
        ));
    }
    let mut staged = OpenOptions::new()
        .write(true)
        .open(&source)
        .await
        .map_err(internal_error)?;
    staged.flush().await.map_err(internal_error)?;
    staged.sync_all().await.map_err(internal_error)?;
    drop(staged);
    atomic_move(source.clone(), destination.clone(), record.allow_overwrite).await?;
    record.completed = true;
    persist_record(&state, &record).await?;
    let elapsed = now_seconds().saturating_sub(record.created_at).max(1);
    info!(
        task_id = %record.id,
        file_name = %record.file_name,
        elapsed_ms = elapsed * 1000,
        average_bytes_per_second = record.size / elapsed,
        "upload completed"
    );
    Ok(Json(SessionResponse::from(&*record)))
}

async fn delete_session(
    State(state): State<AppState>,
    headers: HeaderMap,
    AxumPath(id): AxumPath<Uuid>,
) -> Result<StatusCode, ApiError> {
    let claims = authenticate(&state, &headers).await?;
    let session = load_session(&state, id).await?;
    let record = session.lock().await;
    authorize_record(&record, &claims)?;
    let file_name = record.file_name.clone();
    if let Err(error) = fs::remove_file(part_path(&state, id)).await
        && error.kind() != std::io::ErrorKind::NotFound
    {
        return Err(internal_error(error));
    }
    if let Err(error) = fs::remove_file(metadata_path(&state, id)).await
        && error.kind() != std::io::ErrorKind::NotFound
    {
        return Err(internal_error(error));
    }
    remove_staging_file(&metadata_path(&state, id).with_extension("json.tmp"))
        .await
        .map_err(internal_error)?;
    state.sessions.write().await.remove(&id);
    info!(task_id = %id, file_name = %file_name, "upload cancelled");
    Ok(StatusCode::NO_CONTENT)
}

async fn authenticate(state: &AppState, headers: &HeaderMap) -> Result<TokenClaims, ApiError> {
    if !state.auth.upload_enabled() {
        return Err(ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "upload-disabled", "upload disabled"));
    }
    let value = headers
        .get("authorization")
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.strip_prefix("Bearer "))
        .ok_or_else(|| ApiError::new(StatusCode::UNAUTHORIZED, "missing_token", "missing bearer token"))?;
    let (encoded, signature) = value
        .split_once('.')
        .ok_or_else(|| ApiError::new(StatusCode::UNAUTHORIZED, "invalid_token", "invalid token format"))?;
    let raw_state = fs::read(&state.config.state_path).await.map_err(|_| {
        ApiError::new(StatusCode::UNAUTHORIZED, "invalid_session", "session state is unavailable")
    })?;
    let auth: AuthState = serde_json::from_slice(&raw_state).map_err(|_| {
        ApiError::new(StatusCode::UNAUTHORIZED, "invalid_session", "session state is invalid")
    })?;
    let mut mac = HmacSha256::new_from_slice(auth.upload_signing_key.as_bytes())
        .map_err(|_| ApiError::new(StatusCode::UNAUTHORIZED, "invalid_token", "invalid signing key"))?;
    mac.update(encoded.as_bytes());
    let supplied = URL_SAFE_NO_PAD
        .decode(signature)
        .map_err(|_| ApiError::new(StatusCode::UNAUTHORIZED, "invalid_token", "invalid signature encoding"))?;
    mac.verify_slice(&supplied)
        .map_err(|_| ApiError::new(StatusCode::UNAUTHORIZED, "invalid_token", "token signature mismatch"))?;
    let claims: TokenClaims = serde_json::from_slice(
        &URL_SAFE_NO_PAD
            .decode(encoded)
            .map_err(|_| ApiError::new(StatusCode::UNAUTHORIZED, "invalid_token", "invalid claims encoding"))?,
    )
    .map_err(|_| ApiError::new(StatusCode::UNAUTHORIZED, "invalid_token", "invalid token claims"))?;
    if claims.v != 1
        || claims.exp < now_seconds()
        || claims.sid != auth.session_id
        || claims.epoch != auth.session_epoch
        || Path::new(&claims.root) != state.config.upload_root
    {
        return Err(ApiError::new(
            StatusCode::UNAUTHORIZED,
            "stale_token",
            "token is expired or belongs to a stale session",
        ));
    }
    Ok(claims)
}

fn authorize_record(record: &SessionRecord, claims: &TokenClaims) -> Result<(), ApiError> {
    if record.session_id != claims.sid || record.session_epoch != claims.epoch {
        return Err(ApiError::new(
            StatusCode::UNAUTHORIZED,
            "stale_session",
            "upload belongs to another session epoch",
        ));
    }
    Ok(())
}

async fn load_session(state: &AppState, id: Uuid) -> Result<Arc<Mutex<SessionRecord>>, ApiError> {
    if let Some(cached) = state.sessions.write().await.get_mut(&id) {
        cached.last_access = Instant::now();
        return Ok(cached.record.clone());
    }
    if !state.config.resume_enabled {
        return Err(ApiError::new(StatusCode::NOT_FOUND, "not_found", "upload session not found"));
    }
    let data = fs::read(metadata_path(state, id))
        .await
        .map_err(|_| ApiError::new(StatusCode::NOT_FOUND, "not_found", "upload session not found"))?;
    let record: SessionRecord = serde_json::from_slice(&data).map_err(internal_error)?;
    if record.id != id {
        return Err(ApiError::new(StatusCode::CONFLICT, "invalid_metadata", "session metadata id mismatch"));
    }
    let mut sessions = state.sessions.write().await;
    if let Some(cached) = sessions.get_mut(&id) {
        cached.last_access = Instant::now();
        return Ok(cached.record.clone());
    }
    // Cleanup may have expired the metadata while this request was reading it.
    if !fs::try_exists(metadata_path(state, id)).await.map_err(internal_error)? {
        return Err(ApiError::new(StatusCode::NOT_FOUND, "not_found", "upload session not found"));
    }
    let session = Arc::new(Mutex::new(record));
    sessions.insert(id, CachedSession { record: session.clone(), last_access: Instant::now() });
    Ok(session)
}

async fn persist_record(state: &AppState, record: &SessionRecord) -> Result<(), ApiError> {
    let path = metadata_path(state, record.id);
    let temporary = path.with_extension("json.tmp");
    let data = serde_json::to_vec(record).map_err(internal_error)?;
    let result = async {
        fs::write(&temporary, data).await?;
        fs::rename(&temporary, &path).await
    }.await;
    if result.is_err() {
        let _ = remove_staging_file(&temporary).await;
    }
    result.map_err(internal_error)
}

fn part_path(state: &AppState, id: Uuid) -> PathBuf {
    state.root.join(".staging").join(format!("{id}.part"))
}

fn metadata_path(state: &AppState, id: Uuid) -> PathBuf {
    state.root.join(".staging").join(format!("{id}.json"))
}

fn validate_relative_path(value: &str, allowed_subdirs: &[PathBuf]) -> Result<PathBuf, ApiError> {
    let path = Path::new(value);
    if value.trim().is_empty()
        || value.contains('\0')
        || value.contains('\\')
        || value.contains(':')
        || path.is_absolute()
        || value.starts_with('\\')
        || value.starts_with('/')
    {
        return Err(ApiError::new(StatusCode::BAD_REQUEST, "invalid_path", "path must be relative"));
    }
    let mut clean = PathBuf::new();
    for component in path.components() {
        match component {
            Component::Normal(part) => clean.push(part),
            _ => {
                return Err(ApiError::new(
                    StatusCode::BAD_REQUEST,
                    "invalid_path",
                    "path traversal and prefixes are not allowed",
                ));
            }
        }
    }
    if clean.as_os_str().is_empty() {
        return Err(ApiError::new(StatusCode::BAD_REQUEST, "invalid_path", "file name is empty"));
    }
    if !allowed_subdirs.is_empty()
        && !allowed_subdirs.iter().any(|prefix| clean.starts_with(prefix))
    {
        return Err(ApiError::new(
            StatusCode::FORBIDDEN,
            "directory_not_allowed",
            "target directory is outside the allowed upload directories",
        ));
    }
    Ok(clean)
}

async fn ensure_target_safe(
    state: &AppState,
    relative: &Path,
    create_parent: bool,
) -> Result<PathBuf, ApiError> {
    let parent = relative.parent().unwrap_or_else(|| Path::new(""));
    let mut current = state.root.as_path().to_path_buf();
    for component in parent.components() {
        let Component::Normal(part) = component else {
            return Err(ApiError::new(StatusCode::BAD_REQUEST, "invalid_path", "invalid path component"));
        };
        current.push(part);
        match fs::symlink_metadata(&current).await {
            Ok(metadata) if metadata.file_type().is_symlink() => {
                return Err(ApiError::new(StatusCode::FORBIDDEN, "symlink_rejected", "symlinks are not allowed"));
            }
            Ok(metadata) if !metadata.is_dir() => {
                return Err(ApiError::new(StatusCode::CONFLICT, "invalid_directory", "path parent is not a directory"));
            }
            Ok(_) => {}
            Err(error) if error.kind() == std::io::ErrorKind::NotFound && create_parent => {
                fs::create_dir(&current).await.map_err(internal_error)?;
                reject_symlink(&current).await.map_err(|message| {
                    ApiError::new(StatusCode::FORBIDDEN, "symlink_rejected", message)
                })?;
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => break,
            Err(error) => return Err(internal_error(error)),
        }
    }
    let destination = state.root.join(relative);
    if let Ok(metadata) = fs::symlink_metadata(&destination).await
        && metadata.file_type().is_symlink()
    {
        return Err(ApiError::new(StatusCode::FORBIDDEN, "symlink_rejected", "target symlink is not allowed"));
    }
    if create_parent {
        let canonical_parent = fs::canonicalize(destination.parent().unwrap_or(state.root.as_path()))
            .await
            .map_err(internal_error)?;
        if !canonical_parent.starts_with(state.root.as_path()) {
            return Err(ApiError::new(
                StatusCode::FORBIDDEN,
                "path_escape",
                "target parent escaped the upload root",
            ));
        }
    }
    Ok(destination)
}

async fn reject_symlink(path: &Path) -> Result<(), String> {
    let metadata = fs::symlink_metadata(path)
        .await
        .map_err(|error| format!("inspect {}: {error}", path.display()))?;
    if metadata.file_type().is_symlink() {
        return Err(format!("{} must not be a symlink", path.display()));
    }
    Ok(())
}

async fn atomic_move(source: PathBuf, destination: PathBuf, overwrite: bool) -> Result<(), ApiError> {
    let result = tokio::task::spawn_blocking(move || atomic_move_blocking(&source, &destination, overwrite))
        .await
        .map_err(internal_error)?;
    match result {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => Err(ApiError::new(
            StatusCode::CONFLICT,
            "target_exists",
            "target already exists and overwrite is not allowed",
        )),
        Err(error) => Err(internal_error(error)),
    }
}

#[cfg(target_os = "linux")]
fn atomic_move_blocking(source: &Path, destination: &Path, overwrite: bool) -> std::io::Result<()> {
    if overwrite {
        return std::fs::rename(source, destination);
    }
    use std::{ffi::CString, os::unix::ffi::OsStrExt, os::raw::c_char};
    unsafe extern "C" {
        fn renameat2(
            old_dir_fd: i32,
            old_path: *const c_char,
            new_dir_fd: i32,
            new_path: *const c_char,
            flags: u32,
        ) -> i32;
    }
    const AT_FDCWD: i32 = -100;
    const RENAME_NOREPLACE: u32 = 1;
    let old_path = CString::new(source.as_os_str().as_bytes())
        .map_err(|_| std::io::Error::new(std::io::ErrorKind::InvalidInput, "source path contains NUL"))?;
    let new_path = CString::new(destination.as_os_str().as_bytes())
        .map_err(|_| std::io::Error::new(std::io::ErrorKind::InvalidInput, "target path contains NUL"))?;
    let result = unsafe {
        renameat2(
            AT_FDCWD,
            old_path.as_ptr(),
            AT_FDCWD,
            new_path.as_ptr(),
            RENAME_NOREPLACE,
        )
    };
    if result == 0 {
        Ok(())
    } else {
        let error = std::io::Error::last_os_error();
        if matches!(error.raw_os_error(), Some(22 | 38 | 95)) {
            atomic_link_move(source, destination)
        } else {
            Err(error)
        }
    }
}

#[cfg(not(target_os = "linux"))]
fn atomic_move_blocking(source: &Path, destination: &Path, overwrite: bool) -> std::io::Result<()> {
    if overwrite {
        return std::fs::rename(source, destination);
    }
    atomic_link_move(source, destination)
}

fn atomic_link_move(source: &Path, destination: &Path) -> std::io::Result<()> {
    std::fs::hard_link(source, destination)?;
    std::fs::remove_file(source)
}

async fn verify_checksum(path: PathBuf, checksum: ChecksumRequest, permit: tokio::sync::OwnedSemaphorePermit) -> Result<(), ApiError> {
    let actual = tokio::task::spawn_blocking(move || -> Result<String, std::io::Error> {
        use std::io::Read;
        let _permit = permit;
        let mut file = std::fs::File::open(path)?;
        let mut buffer = vec![0_u8; 1024 * 1024];
        match checksum.algorithm {
            ChecksumAlgorithm::Blake3 => {
                let mut hasher = blake3::Hasher::new();
                loop {
                    let count = file.read(&mut buffer)?;
                    if count == 0 { break; }
                    hasher.update(&buffer[..count]);
                }
                Ok(hasher.finalize().to_hex().to_string())
            }
            ChecksumAlgorithm::Sha256 => {
                let mut hasher = Sha256::new();
                loop {
                    let count = file.read(&mut buffer)?;
                    if count == 0 { break; }
                    hasher.update(&buffer[..count]);
                }
                Ok(format!("{:x}", hasher.finalize()))
            }
        }
    })
    .await
    .map_err(internal_error)?
    .map_err(internal_error)?;
    if !actual.eq_ignore_ascii_case(checksum.value.trim()) {
        return Err(ApiError::new(StatusCode::CONFLICT, "checksum_mismatch", "checksum verification failed"));
    }
    Ok(())
}

fn internal_error(error: impl std::fmt::Display) -> ApiError {
    error!(error = %error, "upload sidecar internal error");
    ApiError::new(StatusCode::INTERNAL_SERVER_ERROR, "internal_error", error.to_string())
}

fn now_seconds() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or(Duration::ZERO)
        .as_secs()
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::body::{Body, to_bytes};
    use http::Request;
    use tower::ServiceExt;

    #[test]
    fn rejects_unsafe_paths() {
        for value in ["", "../escape", "/absolute", r"C:\absolute", r"..\escape"] {
            assert!(validate_relative_path(value, &[]).is_err(), "{value} was accepted");
        }
        assert_eq!(
            validate_relative_path("folder/video.mp4", &[]).unwrap(),
            PathBuf::from("folder/video.mp4")
        );
    }

    #[test]
    fn enforces_allowed_subdirectories() {
        let allowed = vec![PathBuf::from("incoming")];
        assert!(validate_relative_path("incoming/a.bin", &allowed).is_ok());
        assert!(validate_relative_path("other/a.bin", &allowed).is_err());
    }

    #[tokio::test]
    async fn creates_bounded_state() {
        let temp = tempfile::tempdir().unwrap();
        let config = Config {
            listen: "127.0.0.1:0".into(),
            upload_root: temp.path().join("uploads"),
            state_path: temp.path().join("state.json"),
            chunk_size: 1024 * 1024,
            max_concurrency: 2,
            max_file_size: 1024 * 1024 * 1024,
            min_free_bytes: 0,
            resume_enabled: true,
            checksum_enabled: true,
            allowed_subdirs: vec![],
            download_cache_root: temp.path().join("drop-cache"),
            download_root: temp.path().join("download-root"),
            local_link_max_events: 256,
            local_link_allowed_schemes: vec!["http".into(), "https".into(), "mailto".into()],
        };
        let state = build_state(config).await.unwrap();
        assert_eq!(state.permits.available_permits(), 2);
        assert!(state.root.join(".staging").is_dir());
    }

    #[tokio::test]
    async fn atomic_move_never_overwrites_without_permission() {
        let temp = tempfile::tempdir().unwrap();
        let source = temp.path().join("source.part");
        let destination = temp.path().join("existing.bin");
        fs::write(&source, b"new").await.unwrap();
        fs::write(&destination, b"original").await.unwrap();
        let error = atomic_move(source.clone(), destination.clone(), false)
            .await
            .unwrap_err();
        assert_eq!(error.status, StatusCode::CONFLICT);
        assert_eq!(fs::read(&destination).await.unwrap(), b"original");
        assert_eq!(fs::read(&source).await.unwrap(), b"new");
    }

    fn test_token(root: &Path, session_id: &str, epoch: u64, key: &str) -> String {
        let claims = TokenClaims {
            v: 1,
            sid: session_id.into(),
            epoch,
            iat: now_seconds(),
            exp: now_seconds() + 300,
            root: root.to_string_lossy().into_owned(),
            max_file_size: 1024,
            overwrite: false,
        };
        let encoded = URL_SAFE_NO_PAD.encode(serde_json::to_vec(&claims).unwrap());
        let mut mac = HmacSha256::new_from_slice(key.as_bytes()).unwrap();
        mac.update(encoded.as_bytes());
        format!("{encoded}.{}", URL_SAFE_NO_PAD.encode(mac.finalize().into_bytes()))
    }

    #[tokio::test]
    async fn uploads_chunks_and_atomically_completes() {
        let temp = tempfile::tempdir().unwrap();
        let upload_root = temp.path().join("uploads");
        let state_path = temp.path().join("state.json");
        let session_id = "sid_test";
        let epoch = 42;
        let key = "unit-test-signing-key";
        fs::write(
            &state_path,
            serde_json::to_vec(&serde_json::json!({
                "session_id": session_id,
                "session_epoch": epoch,
                "upload_signing_key": key
            }))
            .unwrap(),
        )
        .await
        .unwrap();
        let state = build_state(Config {
            listen: "127.0.0.1:0".into(),
            upload_root: upload_root.clone(),
            state_path,
            chunk_size: 4,
            max_concurrency: 2,
            max_file_size: 1024,
            min_free_bytes: 0,
            resume_enabled: true,
            checksum_enabled: true,
            allowed_subdirs: vec![],
            download_cache_root: temp.path().join("drop-cache"),
            download_root: temp.path().join("download-root"),
            local_link_max_events: 256,
            local_link_allowed_schemes: vec!["http".into(), "https".into(), "mailto".into()],
        })
        .await
        .unwrap();
        let app = router(state.clone());
        let token = test_token(&upload_root, session_id, epoch, key);
        let create = app
            .clone()
            .oneshot(
                Request::post("/upload-api/v1/sessions")
                    .header("authorization", format!("Bearer {token}"))
                    .header("content-type", "application/json")
                    .body(Body::from(r#"{"file_name":"nested/hello.txt","size":5}"#))
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(create.status(), StatusCode::CREATED);
        let created: serde_json::Value =
            serde_json::from_slice(&to_bytes(create.into_body(), 4096).await.unwrap()).unwrap();
        let id = created["id"].as_str().unwrap();

        for (index, body) in [(0, "hell"), (1, "o")] {
            let response = app
                .clone()
                .oneshot(
                    Request::put(format!("/upload-api/v1/sessions/{id}/chunks/{index}"))
                        .header("authorization", format!("Bearer {token}"))
                        .body(Body::from(body))
                        .unwrap(),
                )
                .await
                .unwrap();
            assert_eq!(response.status(), StatusCode::OK);
            if index == 0 {
                // Reconnect after the in-memory cache has been evicted.
                state.sessions.write().await.clear();
            }
        }
        let complete = app
            .clone()
            .oneshot(
                Request::post(format!("/upload-api/v1/sessions/{id}/complete"))
                    .header("authorization", format!("Bearer {token}"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(complete.status(), StatusCode::OK);
        assert_eq!(
            fs::read(upload_root.join("nested/hello.txt")).await.unwrap(),
            b"hello"
        );
        assert!(!part_path(&state, Uuid::parse_str(id).unwrap()).exists());
        state.sessions.write().await.clear();
        let retry = app
            .oneshot(
                Request::post(format!("/upload-api/v1/sessions/{id}/complete"))
                    .header("authorization", format!("Bearer {token}"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(retry.status(), StatusCode::OK);
    }

    #[tokio::test]
    async fn cleanup_expires_completed_sessions_and_preserves_resumption() {
        let temp = tempfile::tempdir().unwrap();
        let state = build_state(Config {
            listen: "127.0.0.1:0".into(),
            upload_root: temp.path().join("uploads"),
            state_path: temp.path().join("state.json"),
            chunk_size: 4,
            max_concurrency: 2,
            max_file_size: 1024,
            min_free_bytes: 0,
            resume_enabled: true,
            checksum_enabled: false,
            allowed_subdirs: vec![],
            download_cache_root: temp.path().join("drop-cache"),
            download_root: temp.path().join("download-root"),
            local_link_max_events: 256,
            local_link_allowed_schemes: vec!["http".into(), "https".into(), "mailto".into()],
        }).await.unwrap();
        let incomplete = SessionRecord {
            id: Uuid::new_v4(),
            file_name: "ongoing.bin".into(),
            size: 8,
            chunk_size: 4,
            uploaded_chunks: BTreeSet::from([0]),
            uploaded_bytes: 4,
            checksum: None,
            allow_overwrite: false,
            session_id: "sid_test".into(),
            session_epoch: 42,
            created_at: now_seconds(),
            completed: false,
        };
        let expired = SessionRecord { id: Uuid::new_v4(), completed: true, ..incomplete.clone() };
        let recent = SessionRecord { id: Uuid::new_v4(), completed: true, ..incomplete.clone() };
        for record in [&incomplete, &expired, &recent] {
            persist_record(&state, record).await.unwrap();
            fs::write(part_path(&state, record.id), b"data").await.unwrap();
            state.sessions.write().await.insert(record.id, CachedSession {
                record: Arc::new(Mutex::new(record.clone())),
                last_access: Instant::now() - SESSION_CACHE_IDLE - Duration::from_secs(1),
            });
        }
        let old_time = SystemTime::now() - COMPLETED_SESSION_RETENTION - Duration::from_secs(1);
        for record in [&incomplete, &expired] {
            std::fs::OpenOptions::new().write(true).open(metadata_path(&state, record.id)).unwrap()
                .set_times(std::fs::FileTimes::new().set_modified(old_time)).unwrap();
        }
        let temporary = metadata_path(&state, Uuid::new_v4()).with_extension("json.tmp");
        fs::write(&temporary, b"interrupted metadata write").await.unwrap();
        std::fs::OpenOptions::new().write(true).open(&temporary).unwrap()
            .set_times(std::fs::FileTimes::new().set_modified(old_time)).unwrap();

        let active = state.sessions.read().await.get(&incomplete.id).unwrap().record.clone();
        prune_session_cache(&state.sessions, false).await;
        assert_eq!(state.sessions.read().await.len(), 3);
        prune_session_cache(&state.sessions, true).await;
        assert!(state.sessions.read().await.contains_key(&incomplete.id));
        drop(active);
        prune_session_cache(&state.sessions, true).await;
        assert!(state.sessions.read().await.is_empty());
        cleanup_completed_sessions(&state.sessions, &state.root).await.unwrap();
        assert!(!metadata_path(&state, expired.id).exists());
        assert!(!part_path(&state, expired.id).exists());
        assert!(metadata_path(&state, recent.id).exists());
        assert!(metadata_path(&state, incomplete.id).exists());
        assert!(part_path(&state, incomplete.id).exists());
        assert!(!temporary.exists());

        let (first, second) = tokio::join!(
            load_session(&state, incomplete.id),
            load_session(&state, incomplete.id),
        );
        let first = first.unwrap();
        let second = second.unwrap();
        assert!(Arc::ptr_eq(&first, &second));
        assert_eq!(first.lock().await.uploaded_bytes, 4);
    }

    #[tokio::test]
    async fn cleanup_tolerates_staging_files_removed_after_enumeration() {
        let temp = tempfile::tempdir().unwrap();
        let sessions = SessionCache::default();
        for suffix in ["json", "json.tmp"] {
            let path = temp.path().join(format!("{}.{suffix}", Uuid::new_v4()));
            fs::write(&path, b"interrupted metadata write").await.unwrap();
        }
        let mut entries = fs::read_dir(temp.path()).await.unwrap();
        let mut checked = 0;
        while let Some(entry) = entries.next_entry().await.unwrap() {
            fs::remove_file(entry.path()).await.unwrap();
            assert!(cleanup_staging_entry(&sessions, temp.path(), entry).await.unwrap().is_none());
            checked += 1;
        }
        assert_eq!(checked, 2);
    }
}
