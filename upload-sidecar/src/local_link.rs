use std::{
    collections::VecDeque,
    sync::{Arc, Mutex},
    time::{SystemTime, UNIX_EPOCH},
};

use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
pub struct LocalLinkEvent {
    pub id: u64,
    pub url: String,
    pub source: String,
    pub ts: u128,
}

#[derive(Debug)]
pub struct LocalLinkQueue {
    capacity: usize,
    next_id: Mutex<u64>,
    changed: tokio::sync::Notify,
    events: Mutex<VecDeque<LocalLinkEvent>>,
}

impl LocalLinkQueue {
    pub fn new(capacity: usize) -> Self {
        Self {
            capacity: capacity.clamp(16, 4096),
            next_id: Mutex::new(1),
            changed: tokio::sync::Notify::new(),
            events: Mutex::new(VecDeque::new()),
        }
    }

    pub fn push(&self, url: String, source: String) -> u64 {
        let mut next_id = self.next_id.lock().unwrap_or_else(|e| e.into_inner());
        let id = *next_id;
        *next_id = next_id.saturating_add(1).max(1);
        let event = LocalLinkEvent {
            id,
            url,
            source,
            ts: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis(),
        };
        let mut events = self.events.lock().unwrap_or_else(|e| e.into_inner());
        if events.len() >= self.capacity {
            events.pop_front();
        }
        events.push_back(event);
        drop(events);
        self.changed.notify_waiters();
        id
    }

    pub async fn wait_for_change(&self, since_id: u64, limit: std::time::Duration) {
        // notify_waiters also wakes Notified futures created before their
        // first poll. Subscribe before inspecting the cursor to close the gap.
        let changed = self.changed.notified();
        let latest = self
            .events
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .back()
            .map(|event| event.id)
            .unwrap_or(0);
        if latest == since_id {
            let _ = tokio::time::timeout(limit, changed).await;
        }
    }

    pub fn pull(&self, since_id: u64) -> (Vec<LocalLinkEvent>, u64) {
        let events = self.events.lock().unwrap_or_else(|e| e.into_inner());
        let latest_id = events.back().map(|event| event.id).unwrap_or(0);
        if latest_id <= since_id {
            return (Vec::new(), latest_id);
        }
        let selected = events.iter().filter(|event| event.id > since_id).cloned().collect();
        (selected, latest_id)
    }
}

pub fn validate_url(raw: &str, allowed_schemes: &[String]) -> Result<String, &'static str> {
    let url = raw.trim();
    if url.is_empty() || url.len() > 4096 || url.chars().any(char::is_control) {
        return Err("invalid url");
    }
    let (scheme, rest) = url.split_once(':').ok_or("invalid url")?;
    let scheme = scheme.to_ascii_lowercase();
    if !allowed_schemes.iter().any(|allowed| allowed == &scheme) {
        return Err("invalid url");
    }
    if scheme == "http" || scheme == "https" {
        let authority = rest.strip_prefix("//").ok_or("invalid url")?;
        let host = authority.split(['/', '?', '#']).next().unwrap_or("");
        if host.is_empty() {
            return Err("invalid url");
        }
    } else if scheme == "mailto" && rest.trim().is_empty() {
        return Err("invalid url");
    }
    Ok(url.to_string())
}

pub type SharedLocalLinkQueue = Arc<LocalLinkQueue>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn queue_is_bounded_and_preserves_monotonic_ids() {
        let queue = LocalLinkQueue::new(16);
        for index in 0..20 {
            queue.push(format!("https://example.com/{index}"), "test".into());
        }
        let (events, latest) = queue.pull(0);
        assert_eq!(events.len(), 16);
        assert_eq!(events.first().unwrap().id, 5);
        assert_eq!(latest, 20);
    }

    #[tokio::test]
    async fn idle_pull_wakes_all_views_and_never_waits_on_a_stale_cursor() {
        use std::time::Duration;
        let queue = LocalLinkQueue::new(16);
        let wait = |cursor| queue.wait_for_change(cursor, Duration::from_secs(8));
        let limit = Duration::from_secs(1);
        tokio::time::timeout(limit, async {
            tokio::join!(wait(0), wait(0), async {
                tokio::task::yield_now().await;
                queue.push("https://example.com".into(), "test".into());
            });
            wait(0).await;
            wait(50).await;
        })
        .await
        .expect("delivery or cursor reset stuck");
        assert_eq!(queue.pull(0).0.len(), 1);
        assert!(tokio::time::timeout(Duration::from_millis(15), wait(1))
            .await
            .is_err());
        tokio::time::timeout(limit, queue.wait_for_change(1, Duration::from_millis(10)))
            .await
            .expect("heartbeat stuck");
        assert_eq!(queue.pull(1).0.len(), 0);
    }

    #[test]
    fn validates_allowed_schemes_and_rejects_control_characters() {
        let allowed = vec!["http".into(), "https".into(), "mailto".into()];
        assert!(validate_url("https://example.com/path", &allowed).is_ok());
        assert!(validate_url("mailto:user@example.com", &allowed).is_ok());
        assert!(validate_url("file:///etc/passwd", &allowed).is_err());
        assert!(validate_url("https://example.com/\r\nHeader: x", &allowed).is_err());
        assert!(validate_url("https:///missing-host", &allowed).is_err());
    }
}
