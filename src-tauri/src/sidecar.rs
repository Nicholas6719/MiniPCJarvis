//! Spawns, health-checks, and restarts the Python sidecar. The user never
//! launches anything manually — this module is why.

use rand::Rng;
use serde::Serialize;
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;

#[derive(Clone, Serialize)]
pub struct SidecarInfo {
    pub port: u16,
    pub token: String,
}

pub struct Sidecar {
    info: Mutex<SidecarInfo>,
    child: Mutex<Option<Child>>,
    resource_dir: Option<PathBuf>,
}

/// One line in %APPDATA%\\JARVIS\\logs\\supervisor.log. The supervisor's own
/// messages went to a console a windowed app does not have, so on 2026-12-24
/// JARVIS was gone for three minutes and nothing anywhere said who had
/// stopped him or why.
pub fn supervisor_log(msg: &str) {
    eprintln!("[jarvis] {msg}");
    let Some(base) = std::env::var_os("APPDATA") else {
        return;
    };
    let dir = PathBuf::from(base).join("JARVIS").join("logs");
    let _ = std::fs::create_dir_all(&dir);
    let path = dir.join("supervisor.log");
    if std::fs::metadata(&path).map(|m| m.len() > 512 * 1024).unwrap_or(false) {
        let _ = std::fs::rename(&path, dir.join("supervisor.1.log"));
    }
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
        use std::io::Write;
        let secs = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(f, "{} {msg}", local_time(secs));
    }
}

/// Local wall-clock time, so this log lines up with sidecar.log.
#[cfg(windows)]
fn local_time(_unix: u64) -> String {
    #[repr(C)]
    #[derive(Default)]
    struct SystemTime {
        year: u16,
        month: u16,
        day_of_week: u16,
        day: u16,
        hour: u16,
        minute: u16,
        second: u16,
        ms: u16,
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GetLocalTime(t: *mut SystemTime);
    }
    let mut t = SystemTime::default();
    unsafe { GetLocalTime(&mut t) };
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
        t.year, t.month, t.day, t.hour, t.minute, t.second
    )
}

#[cfg(not(windows))]
fn local_time(unix: u64) -> String {
    unix.to_string()
}

/// How full the machine's memory is, in percent (0 when it can't be read).
#[cfg(windows)]
pub fn memory_load() -> u32 {
    #[repr(C)]
    struct MemoryStatusEx {
        length: u32,
        load: u32,
        rest: [u64; 7],
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GlobalMemoryStatusEx(m: *mut MemoryStatusEx) -> i32;
    }
    let mut m = MemoryStatusEx {
        length: std::mem::size_of::<MemoryStatusEx>() as u32,
        load: 0,
        rest: [0; 7],
    };
    if unsafe { GlobalMemoryStatusEx(&mut m) } == 0 {
        return 0;
    }
    m.load
}

#[cfg(not(windows))]
pub fn memory_load() -> u32 {
    0
}

/// Missed health checks in a row before a live process counts as wedged.
/// SLOW IS NOT DEAD: at 97% memory Windows pages everything and a healthy
/// sidecar can miss a minute of checks (2026-12-24 20:59; the scanner console
/// missed the same ones). Rebuilding it then costs him three minutes and
/// loads the machine further, so a full machine buys it more time.
pub fn wedged_after(memory_load: u32) -> u8 {
    if memory_load >= 92 {
        9
    } else {
        3
    }
}

fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .and_then(|l| l.local_addr())
        .map(|a| a.port())
        .unwrap_or(8790)
}

fn random_token() -> String {
    let mut rng = rand::thread_rng();
    (0..32)
        .map(|_| format!("{:x}", rng.gen_range(0..16)))
        .collect()
}

/// Locate the sidecar entry. Dev: repo checkout + venv python.
/// Prod: bundled PyInstaller exe under the app's resource dir.
fn sidecar_command(resource_dir: Option<PathBuf>) -> Option<Command> {
    // Production layout: <resources>/sidecar/jarvis-sidecar.exe
    if let Some(res) = resource_dir {
        let exe = res.join("sidecar").join("jarvis-sidecar.exe");
        if exe.exists() {
            return Some(Command::new(exe));
        }
    }
    // Dev layout: ../sidecar/main.py with ../sidecar/.venv
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let sidecar_dir = manifest.parent()?.join("sidecar");
    let py = sidecar_dir.join(".venv").join("Scripts").join("python.exe");
    let main = sidecar_dir.join("main.py");
    if py.exists() && main.exists() {
        let mut cmd = Command::new(py);
        cmd.arg(main).current_dir(sidecar_dir);
        return Some(cmd);
    }
    None
}

impl Sidecar {
    fn spawn_child(
        resource_dir: &Option<PathBuf>,
        info: &SidecarInfo,
    ) -> Result<Child, String> {
        let mut cmd = sidecar_command(resource_dir.clone())
            .ok_or("sidecar runtime not found".to_string())?;
        // The token is written to the child's stdin, never passed as an argument:
        // any local process can read another process's command line on Windows.
        cmd.arg("--port")
            .arg(info.port.to_string())
            .arg("--token-stdin")
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        let mut child = cmd.spawn().map_err(|e| format!("sidecar spawn: {e}"))?;
        // hand over the token, then close the pipe so the child's read returns
        if let Some(mut stdin) = child.stdin.take() {
            use std::io::Write;
            let _ = writeln!(stdin, "{}", info.token);
            let _ = stdin.flush();
        }
        Ok(child)
    }

    pub fn start(resource_dir: Option<PathBuf>) -> Result<Self, String> {
        let info = SidecarInfo {
            port: free_port(),
            token: random_token(),
        };
        let child = Self::spawn_child(&resource_dir, &info)?;
        Ok(Self {
            info: Mutex::new(info),
            child: Mutex::new(Some(child)),
            resource_dir,
        })
    }

    /// Where the sidecar is listening and how to talk to it. A snapshot: the
    /// port can change across a restart (below), so callers ask each time
    /// rather than remembering.
    pub fn info(&self) -> SidecarInfo {
        self.info.lock().unwrap().clone()
    }

    /// Respawn with the same token and, where possible, the same port so the
    /// UI's connection info stays valid.
    ///
    /// `free_port()` binds a port and releases it; anything on the machine can
    /// take it in the gap, and a sidecar restarted onto a taken port fails to
    /// bind, dies, and is restarted onto the same taken port until the
    /// supervisor gives up — "OFFLINE" for ten minutes at a time. So the port
    /// is checked first, and a taken one is replaced. The HUD re-reads the
    /// info on every reconnect, so a new port reaches it.
    pub fn restart(&self) -> Result<(), String> {
        self.stop();
        let mut info = self.info();
        if TcpListener::bind(("127.0.0.1", info.port)).is_err() {
            let fresh = free_port();
            supervisor_log(&format!(
                "port {} was taken while the sidecar was down - moving to {}",
                info.port, fresh
            ));
            info.port = fresh;
        }
        let child = Self::spawn_child(&self.resource_dir, &info)?;
        *self.info.lock().unwrap() = info;
        *self.child.lock().unwrap() = Some(child);
        Ok(())
    }

    pub fn is_alive(&self) -> bool {
        let mut guard = self.child.lock().unwrap();
        if let Some(child) = guard.as_mut() {
            matches!(child.try_wait(), Ok(None))
        } else {
            false
        }
    }

    /// Does it actually ANSWER? `is_alive` only asks whether the process still
    /// exists, which is a different question and a much weaker one: on
    /// 2026-08-30 a dead audio device deadlocked the sidecar's event loop, and
    /// because the process was still there the supervisor watched it be frozen
    /// for forty minutes without ever restarting it. He had no assistant and
    /// nothing noticed. Liveness is answering, not existing.
    pub async fn is_responding(&self) -> bool {
        let client = reqwest::Client::new();
        matches!(
            client
                .get(format!("http://127.0.0.1:{}/health", self.info().port))
                .timeout(Duration::from_secs(5))
                .send()
                .await,
            Ok(resp) if resp.status().is_success()
        )
    }

    pub async fn wait_healthy(&self, timeout: Duration) -> bool {
        let url = format!("http://127.0.0.1:{}/health", self.info().port);
        let client = reqwest::Client::new();
        let deadline = std::time::Instant::now() + timeout;
        while std::time::Instant::now() < deadline {
            if let Ok(resp) = client
                .get(&url)
                .timeout(Duration::from_secs(2))
                .send()
                .await
            {
                if resp.status().is_success() {
                    return true;
                }
            }
            tokio::time::sleep(Duration::from_millis(500)).await;
        }
        false
    }

    pub fn stop(&self) {
        let mut guard = self.child.lock().unwrap();
        if let Some(mut child) = guard.take() {
            // Kill the whole tree — the sidecar spawns llama-server, which a
            // plain kill() would orphan on Windows.
            #[cfg(windows)]
            {
                // CREATE_NO_WINDOW, like the spawn above. taskkill is a
                // console program; without the flag every close and every
                // supervisor restart flashed a command prompt on his screen —
                // the same defect the sidecar's own launchers all carry the
                // flag for.
                use std::os::windows::process::CommandExt;
                const CREATE_NO_WINDOW: u32 = 0x0800_0000;
                let _ = Command::new("taskkill")
                    .args(["/F", "/T", "/PID", &child.id().to_string()])
                    .creation_flags(CREATE_NO_WINDOW)
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .status();
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

impl Drop for Sidecar {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_full_machine_buys_a_slow_sidecar_more_time() {
        assert_eq!(wedged_after(60), 3);
        assert_eq!(wedged_after(91), 3);
        assert_eq!(wedged_after(97), 9);
        assert_eq!(wedged_after(0), 3); // unreadable: the ordinary patience
    }

    #[cfg(windows)]
    #[test]
    fn memory_and_time_are_read_from_windows() {
        let m = memory_load();
        assert!(m > 0 && m <= 100, "{m}");
        assert!(local_time(0).starts_with("20"), "{}", local_time(0));
    }
}
