//! The single owner of connection state (spec sections 4.2 / 5.3).
//!
//! One worker owns `parallel LAN/WAN discovery -> navigate -> monitor`.
//! and is the only place that writes the connection snapshot. Every attempt
//! carries a generation number: results of superseded tasks are dropped
//! before they can navigate the webview or publish state, which fixes the
//! old race where a stale task could overwrite a newer connection result.

use crate::discovery::{
    CancelToken, PROBE_INTERVAL, TargetKind, endpoint_is_alive,
    race::{DiscoveryRace, remember_lan},
};
use crate::protocol::{
    ConnectionPhase, ConnectionSnapshotV1, EVENT_CONNECTION_STATUS, LinkKind, SHELL_LABEL,
    error_code, now_iso8601, retry_backoff,
};
use mdns_sd::ServiceDaemon;
use std::{
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering},
        mpsc::{self, Receiver, RecvTimeoutError, Sender},
    },
    thread,
    time::{Duration, Instant},
};
use tauri::{AppHandle, Emitter, Manager, Webview};
use url::Url;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ManagerCommand {
    Reconnect,
    Refresh,
    Shutdown,
}

struct ManagerInner {
    app: AppHandle,
    remote: Webview,
    waiting_url: Url,
    snapshot: Mutex<ConnectionSnapshotV1>,
    generation: Arc<AtomicU64>,
    failed_attempts: AtomicU32,
    config: Arc<Mutex<crate::protocol::ClientConfigV1>>,
    session_origin: Arc<Mutex<Option<String>>>,
    page_loaded: AtomicBool,
    document_finished: AtomicBool,
}

pub struct ConnectionManager {
    inner: Arc<ManagerInner>,
    commands: Sender<ManagerCommand>,
    receiver: Mutex<Option<Receiver<ManagerCommand>>>,
}

impl ConnectionManager {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        app: AppHandle,
        remote: Webview,
        waiting_url: Url,
        config: Arc<Mutex<crate::protocol::ClientConfigV1>>,
        session_origin: Arc<Mutex<Option<String>>>,
    ) -> Self {
        let (commands, receiver) = mpsc::channel();
        Self {
            inner: Arc::new(ManagerInner {
                app,
                remote,
                waiting_url,
                snapshot: Mutex::new(ConnectionSnapshotV1::default()),
                generation: Arc::new(AtomicU64::new(0)),
                failed_attempts: AtomicU32::new(0),
                config,
                session_origin,
                page_loaded: AtomicBool::new(false),
                document_finished: AtomicBool::new(false),
            }),
            commands,
            receiver: Mutex::new(Some(receiver)),
        }
    }

    /// Spawn the single connection worker. Must be called exactly once.
    pub fn start(&self) {
        let Some(receiver) = self.receiver.lock().ok().and_then(|mut slot| slot.take()) else {
            return;
        };
        let inner = self.inner.clone();
        thread::Builder::new()
            .name("axiver-connection".to_string())
            .spawn(move || connection_worker(inner, receiver))
            .expect("spawn connection worker");
    }

    /// Queue a full re-discovery (never equivalent to a plain page reload).
    /// The generation bump also aborts an in-flight attempt early.
    pub fn reconnect(&self) {
        self.inner.generation.fetch_add(1, Ordering::SeqCst);
        let _ = self.commands.send(ManagerCommand::Reconnect);
    }

    pub fn snapshot(&self) -> ConnectionSnapshotV1 {
        self.inner
            .snapshot
            .lock()
            .map(|guard| guard.clone())
            .unwrap_or_default()
    }

    /// Store a saved configuration; trigger reconnect only on real change
    /// (spec section 5.2: 有变更才触发重连).
    pub fn apply_saved_config(&self, next: crate::protocol::ClientConfigV1) {
        let changed = {
            let Ok(mut current) = self.inner.config.lock() else {
                return;
            };
            let changed = *current != next;
            *current = next;
            changed
        };
        if changed {
            self.reconnect();
        }
    }

    /// `client_refresh_remote`: reload the current page only. Does not
    /// re-run discovery and never switches LAN/WAN targets.
    pub fn note_manual_refresh(&self) {
        {
            let Ok(mut snapshot) = self.inner.snapshot.lock() else {
                return;
            };
            if snapshot.target_url.is_none() {
                return;
            }
            snapshot.page_loaded = Some(false);
        }
        self.inner.document_finished.store(false, Ordering::SeqCst);
        self.inner.page_loaded.store(false, Ordering::SeqCst);
        let _ = self.inner.remote.reload();
        let _ = self.commands.send(ManagerCommand::Refresh);
        self.update(|snapshot| {
            if matches!(
                snapshot.phase,
                ConnectionPhase::Connected | ConnectionPhase::LoadingPage
            ) {
                snapshot.phase = ConnectionPhase::LoadingPage;
                snapshot.detail = "正在刷新远程页面".to_string();
                snapshot.page_loaded = Some(false);
                snapshot.last_checked_at = Some(now_iso8601());
            }
        });
    }

    pub fn is_ready(&self) -> bool {
        self.inner.page_loaded.load(Ordering::SeqCst)
    }

    // Finished also fires for WebView2 error documents. Check the document
    // separately on the worker, never block the UI thread on script execution.
    pub fn on_page_finished(&self, url: &Url) {
        let expected = self
            .inner
            .session_origin
            .lock()
            .ok()
            .and_then(|v| v.clone());
        if expected.is_some()
            && crate::webview::http_origin(url).is_some()
            && url.host_str() != Some("tauri.localhost")
            && crate::webview::navigation_allowed(url, expected.as_deref())
        {
            self.inner.document_finished.store(true, Ordering::SeqCst);
            // Login redirects are separate documents with their own first frame.
            if self.inner.page_loaded.swap(false, Ordering::SeqCst) {
                self.update(|s| {
                    s.phase = ConnectionPhase::LoadingPage;
                    s.page_loaded = Some(false);
                    s.detail = "正在等待远程画面".into();
                });
                let _ = self.commands.send(ManagerCommand::Refresh);
            }
        }
    }

    fn update<F>(&self, mutate: F)
    where
        F: FnOnce(&mut ConnectionSnapshotV1),
    {
        self.inner.update(mutate);
    }
}

impl ManagerInner {
    fn document_status(&self) -> String {
        let (tx, rx) = mpsc::channel();
        let _ = self.remote.eval_with_callback(
            include_str!("../ui/remote-compat/session-status.js"),
            move |value| {
                let _ = tx.send(value);
            },
        );
        rx.recv_timeout(Duration::from_millis(400))
            .ok()
            .and_then(|json| serde_json::from_str(&json).ok())
            .unwrap_or_default()
    }

    fn mark_connected(&self) {
        self.page_loaded.store(true, Ordering::SeqCst);
        self.failed_attempts.store(0, Ordering::SeqCst);
        self.update(|snapshot| {
            if snapshot.phase == ConnectionPhase::LoadingPage || snapshot.page_loaded == Some(false)
            {
                snapshot.phase = match snapshot.kind {
                    LinkKind::None => snapshot.phase,
                    _ => ConnectionPhase::Connected,
                };
                snapshot.detail = match snapshot.kind {
                    LinkKind::Lan => "当前连接：局域网".to_string(),
                    LinkKind::Wan => "当前连接：广域地址".to_string(),
                    LinkKind::None => snapshot.detail.clone(),
                };
                snapshot.page_loaded = Some(true);
                snapshot.transport_reachable = Some(true);
                snapshot.error_code = None;
                snapshot.last_checked_at = Some(now_iso8601());
            }
        });
    }

    /// Apply a mutation to the snapshot, bump the monotonic revision, emit
    /// the Tauri event and push the same payload to the Shell window.
    fn update<F>(&self, mutate: F)
    where
        F: FnOnce(&mut ConnectionSnapshotV1),
    {
        let payload = {
            let Ok(mut snapshot) = self.snapshot.lock() else {
                return;
            };
            mutate(&mut snapshot);
            snapshot.revision += 1;
            match serde_json::to_string(&*snapshot) {
                Ok(json) => json,
                Err(_) => return,
            }
        };
        // Listeners may read the manager again; emit after releasing its lock.
        let snapshot = self.snapshot.lock().ok().map(|guard| guard.clone());
        if let Some(snapshot) = snapshot {
            let _ = self.app.emit(EVENT_CONNECTION_STATUS, &snapshot);
        }
        if let Some(shell) = self.app.get_webview(SHELL_LABEL) {
            let _ = shell.eval(format!(
                "window.__AXIVER_SHELL__&&window.__AXIVER_SHELL__.onStatus({payload});"
            ));
        }
    }

    fn reset_target_fields(&self) {
        if let Some(ui) = self.app.try_state::<Arc<crate::ui_layout::UiController>>() {
            ui.close_tool();
        }
        self.page_loaded.store(false, Ordering::SeqCst);
        if let Ok(mut guard) = self.session_origin.lock() {
            *guard = None;
        }
    }
}

impl Drop for ConnectionManager {
    fn drop(&mut self) {
        let _ = self.commands.send(ManagerCommand::Shutdown);
    }
}

fn connection_worker(inner: Arc<ManagerInner>, receiver: Receiver<ManagerCommand>) {
    let (mdns, mdns_error) = match ServiceDaemon::new() {
        Ok(daemon) => (Some(Arc::new(Mutex::new(daemon))), None),
        Err(error) => (None, Some(format!("mDNS 初始化失败：{error}"))),
    };
    // None = start discovery immediately; Some(delay) = wait before retrying.
    let mut wait_before_retry: Option<Duration> = None;
    let mut lan_fallback = false;
    let mut stream_retried = false;

    loop {
        // ---- command gate -------------------------------------------------
        if let Some(delay) = wait_before_retry.take() {
            match receiver.recv_timeout(delay) {
                Ok(ManagerCommand::Shutdown) => return,
                Ok(ManagerCommand::Reconnect | ManagerCommand::Refresh)
                | Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return,
            }
        }
        // Coalesce queued reconnect requests into one task.
        while let Ok(command) = receiver.try_recv() {
            match command {
                ManagerCommand::Shutdown => return,
                ManagerCommand::Reconnect | ManagerCommand::Refresh => {}
            }
        }

        let current = inner
            .config
            .lock()
            .map(|guard| guard.clone())
            .unwrap_or_default();
        let generation = inner.generation.fetch_add(1, Ordering::SeqCst) + 1;
        let cancel = CancelToken {
            my_generation: generation,
            live: Some(inner.generation.clone()),
            stopped: None,
        };
        let is_stale = || inner.generation.load(Ordering::SeqCst) != generation;
        inner.reset_target_fields();
        let started = Instant::now();
        inner.document_finished.store(false, Ordering::SeqCst);
        crate::connection_log::record("attempt_start", 0, "parallel_lan_wan");
        let cache_path = crate::config::portable_root().join("axiver-client-data/last-lan.json");
        let mut discovery_error: Option<(String, String)> = mdns_error
            .clone()
            .map(|detail| (error_code::MDNS_UNAVAILABLE.to_string(), detail));
        inner.update(|snapshot| {
            snapshot.phase = ConnectionPhase::DiscoveringLan;
            snapshot.kind = LinkKind::None;
            snapshot.target_url = None;
            snapshot.detail = if current.wide_url.trim().is_empty() {
                format!("正在并行嗅探 {} 与同网段", current.broadcast_name)
            } else {
                format!("正在同时探测 {} 的内网与外网", current.broadcast_name)
            };
            snapshot.error_code = None;
            snapshot.transport_reachable = None;
            snapshot.page_loaded = None;
            snapshot.last_checked_at = Some(now_iso8601());
        });
        let scan_only = std::mem::take(&mut lan_fallback);
        let mut race = DiscoveryRace::start(
            mdns.clone(),
            &current.broadcast_name,
            if scan_only { "" } else { &current.wide_url },
            &cache_path,
            &cancel,
        );
        let endpoint = loop {
            if is_stale() {
                break None;
            }
            if let Some(result) = race.next() {
                let outcome = match &result.endpoint {
                    Ok(Some(_)) => "reachable",
                    Ok(None) => "no_match",
                    Err(_) => "failed",
                };
                crate::connection_log::record(
                    "probe_finished",
                    result.elapsed_ms,
                    &format!("{}:{outcome}", result.source),
                );
                match result.endpoint {
                    Ok(Some(found)) => {
                        if let Some(selected) = race.consider(found, Instant::now()) {
                            break Some(selected);
                        }
                    }
                    Err(reason) => {
                        discovery_error = Some((error_code::TARGET_UNREACHABLE.to_string(), reason))
                    }
                    Ok(None) => {}
                }
            }
            if let Some(selected) = race.ready(Instant::now()) {
                break Some(selected);
            }
            if race.finished() {
                break None;
            }
        };
        drop(race);
        if is_stale() {
            continue;
        }
        if let Some(endpoint) = &endpoint {
            remember_lan(&cache_path, &current.broadcast_name, endpoint);
            crate::connection_log::record(
                "target_selected",
                started.elapsed().as_millis(),
                if endpoint.kind == TargetKind::Lan {
                    "lan"
                } else {
                    "wan"
                },
            );
        }

        if scan_only && endpoint.is_none() {
            // The LAN scan already provided a retry delay. Return to WebView2.
            continue;
        }

        // ---- no target: backoff and retry -----------------------------------
        let Some(endpoint) = endpoint else {
            inner.failed_attempts.fetch_add(1, Ordering::SeqCst);
            let attempts = inner.failed_attempts.load(Ordering::SeqCst);
            let (code, detail) = match &discovery_error {
                Some((code, detail)) => (Some(code.clone()), detail.clone()),
                None => (
                    Some(error_code::LAN_NOT_FOUND.to_string()),
                    "mDNS 与同网段扫描均未找到匹配项目".to_string(),
                ),
            };
            inner.update(|snapshot| {
                snapshot.phase = ConnectionPhase::Disconnected;
                snapshot.kind = LinkKind::None;
                snapshot.target_url = None;
                snapshot.detail = detail;
                snapshot.error_code = code;
                snapshot.transport_reachable = Some(false);
                snapshot.page_loaded = Some(false);
                snapshot.last_checked_at = Some(now_iso8601());
            });
            wait_before_retry = Some(retry_backoff(attempts.saturating_sub(1)));
            continue;
        };

        // ---- navigate -------------------------------------------------------
        if let Ok(mut guard) = inner.session_origin.lock() {
            *guard = crate::webview::http_origin(&endpoint.url);
        }
        inner.page_loaded.store(false, Ordering::SeqCst);
        let kind = match endpoint.kind {
            TargetKind::Lan => LinkKind::Lan,
            TargetKind::Wan => LinkKind::Wan,
            TargetKind::None => LinkKind::None,
        };
        inner.update(|snapshot| {
            snapshot.phase = ConnectionPhase::LoadingPage;
            snapshot.kind = kind;
            snapshot.target_url = Some(endpoint.url.as_str().to_string());
            snapshot.detail = match endpoint.kind {
                TargetKind::Wan => "正在连接广域地址".to_string(),
                _ => "正在连接局域网容器".to_string(),
            };
            snapshot.error_code = None;
            snapshot.transport_reachable = endpoint.socket.map(|_| true);
            snapshot.page_loaded = Some(false);
            snapshot.last_checked_at = Some(now_iso8601());
        });
        if inner.remote.navigate(endpoint.url.clone()).is_err() || is_stale() {
            if !is_stale() {
                inner.update(|snapshot| {
                    snapshot.phase = ConnectionPhase::Disconnected;
                    snapshot.detail = "页面打开失败".to_string();
                    snapshot.error_code = Some(error_code::PAGE_LOAD_FAILED.to_string());
                    snapshot.page_loaded = Some(false);
                });
                inner.failed_attempts.fetch_add(1, Ordering::SeqCst);
                wait_before_retry = Some(retry_backoff(
                    inner
                        .failed_attempts
                        .load(Ordering::SeqCst)
                        .saturating_sub(1),
                ));
            }
            continue;
        }
        crate::connection_log::record(
            "navigation_started",
            started.elapsed().as_millis(),
            "remote",
        );

        let mut loading_since = Instant::now();
        let mut missed = 0;
        let mut waiting = false;
        loop {
            let ready = inner.page_loaded.load(Ordering::SeqCst);
            let interval = if ready {
                PROBE_INTERVAL
            } else if waiting && stream_retried {
                Duration::from_secs(2)
            } else {
                Duration::from_millis(300)
            };
            match receiver.recv_timeout(interval) {
                Ok(ManagerCommand::Shutdown) | Err(RecvTimeoutError::Disconnected) => return,
                Ok(ManagerCommand::Refresh) => {
                    loading_since = Instant::now();
                    waiting = false;
                    stream_retried = false;
                    continue;
                }
                Ok(ManagerCommand::Reconnect) => {
                    stream_retried = false;
                    break;
                }
                Err(RecvTimeoutError::Timeout) => {}
            }
            if is_stale() {
                break;
            }
            if !inner.page_loaded.load(Ordering::SeqCst) {
                if ready {
                    loading_since = Instant::now();
                    waiting = false;
                }
                let status = if inner.document_finished.load(Ordering::SeqCst) {
                    inner.document_status()
                } else {
                    String::new()
                };
                if is_stale() {
                    break;
                }
                match status.as_str() {
                    "hidden" => {
                        loading_since = Instant::now();
                        continue;
                    }
                    "video" | "canvas" | "interactive" | "login" | "paused" => {
                        crate::connection_log::record(
                            "page_loaded",
                            started.elapsed().as_millis(),
                            &status,
                        );
                        inner.mark_connected();
                        stream_retried = false;
                        continue;
                    }
                    "waiting" => {
                        if !waiting {
                            crate::connection_log::record(
                                "waiting_for_frame",
                                started.elapsed().as_millis(),
                                "stream",
                            );
                            waiting = true;
                            loading_since = Instant::now();
                            inner.update(|s| s.detail = "正在等待远程画面".into());
                        }
                        // One automatic reconnect only. Leave further recovery
                        // to the server instead of repeatedly resetting a session.
                        if stream_retried || loading_since.elapsed() < Duration::from_secs(4) {
                            continue;
                        }
                        stream_retried = true;
                    }
                    "unavailable" => {}
                    _ if loading_since.elapsed() < Duration::from_secs(12) => continue,
                    _ => {}
                }
                let reason = match status.as_str() {
                    "waiting" => "stream_wait",
                    "unavailable" => "browser_error",
                    _ => "navigation_timeout",
                };
                crate::connection_log::record("retry", started.elapsed().as_millis(), reason);
                let failures = inner.failed_attempts.fetch_add(1, Ordering::SeqCst);
                lan_fallback = endpoint.kind == TargetKind::Wan && failures == 0 && !waiting;
                inner.update(|s| {
                    s.phase = ConnectionPhase::Reconnecting;
                    s.detail = "页面未就绪，正在重新连接".into();
                    s.error_code = Some(error_code::PAGE_LOAD_FAILED.into());
                });
                if failures > 0 {
                    wait_before_retry = Some(retry_backoff(failures - 1));
                }
                break;
            }
            let Some(alive) = endpoint_is_alive(&endpoint) else {
                continue;
            };
            if is_stale() {
                break;
            }
            missed = if alive { 0 } else { missed + 1 };
            inner.update(|s| {
                s.transport_reachable = Some(alive);
                s.last_checked_at = Some(now_iso8601());
            });
            if missed >= 2 {
                let _ = inner.remote.navigate(inner.waiting_url.clone());
                break;
            }
        }
    }
}
