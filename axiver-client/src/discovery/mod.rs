//! LAN discovery: mDNS browsing, HTTP identity endpoint and the subnet scan
//! fallback. Protocol constants and timings are preserved from the legacy
//! client (spec section 3) — see `contract_discovery` integration tests.

pub mod identity;
pub mod mdns;
pub mod race;
pub mod subnet;

use serde::{Deserialize, Serialize};
use std::{
    net::{SocketAddr, TcpStream},
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    time::Duration,
};
use url::Url;

pub const SERVICE_TYPE: &str = "_axisnsbox._tcp.local.";
pub const SERVICE_ID: &str = "wechat-selkies";
pub const DISCOVERY_TIMEOUT: Duration = Duration::from_secs(4);
pub const PROBE_INTERVAL: Duration = Duration::from_secs(8);
pub const PROBE_TIMEOUT: Duration = Duration::from_millis(1800);
pub const SUBNET_PROBE_TIMEOUT: Duration = Duration::from_millis(280);
pub const SUBNET_SCAN_WORKERS: usize = 32;
pub const SUBNET_MAX_NETWORKS: usize = 4;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TargetKind {
    None,
    Lan,
    Wan,
}

#[derive(Clone, Debug)]
pub struct Endpoint {
    pub url: Url,
    pub socket: Option<SocketAddr>,
    pub kind: TargetKind,
    pub identity_port: Option<u16>,
}

/// Token used by every discovery stage to drop stale work when a newer
/// generation has started (spec section 5.3: single owner + cancellation).
/// With `live` wired to the connection worker's counter, a queued user
/// command (reconnect / force WAN) aborts long probes *mid-scan* instead of
/// only at stage boundaries; `current_generation` stays as the fallback
/// source for unit tests.
#[derive(Clone, Debug)]
pub struct CancelToken {
    pub my_generation: u64,
    pub live: Option<Arc<AtomicU64>>,
    pub stopped: Option<Arc<AtomicBool>>,
}

impl CancelToken {
    pub fn is_stale(&self, current_generation: u64) -> bool {
        if self
            .stopped
            .as_ref()
            .is_some_and(|flag| flag.load(Ordering::SeqCst))
        {
            return true;
        }
        match &self.live {
            Some(live) => live.load(Ordering::SeqCst) != self.my_generation,
            None => current_generation != self.my_generation,
        }
    }
}

/// WebView2 owns WAN DNS, proxy selection and address-family fallback.
pub fn wan_target(value: &str) -> Option<Endpoint> {
    let url = Url::parse(value).ok()?;
    if !matches!(url.scheme(), "http" | "https") || url.host_str().is_none() {
        return None;
    }
    Some(Endpoint {
        url,
        socket: None,
        kind: TargetKind::Wan,
        identity_port: None,
    })
}

pub fn endpoint_is_alive(endpoint: &Endpoint) -> Option<bool> {
    endpoint
        .socket
        .map(|socket| TcpStream::connect_timeout(&socket, PROBE_TIMEOUT).is_ok())
}
