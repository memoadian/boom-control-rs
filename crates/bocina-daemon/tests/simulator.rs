use std::io::{self, BufRead, BufReader, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

use bocina_client::Client;
use bocina_core::{Command as Request, PowerAction};
use serde_json::{Value, json};

struct Simulator {
    child: Child,
    socket: PathBuf,
}

impl Simulator {
    fn start() -> Self {
        let child = Command::new(env!("CARGO_BIN_EXE_bocina-daemon"))
            .arg("--simulate")
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut simulator = Self {
            child,
            socket: PathBuf::new(),
        };
        let mut line = String::new();
        BufReader::new(simulator.child.stdout.take().unwrap())
            .read_line(&mut line)
            .unwrap();
        assert!(
            !line.trim_end().is_empty(),
            "el simulador no anunció su socket"
        );
        simulator.socket = line.trim_end().into();
        simulator
    }

    fn connect(&self) -> UnixStream {
        let stream = UnixStream::connect(&self.socket).unwrap();
        let limit = Some(Duration::from_secs(2));
        stream.set_read_timeout(limit).unwrap();
        stream.set_write_timeout(limit).unwrap();
        stream
    }

    fn send(&self, bytes: &[u8]) -> Value {
        let mut stream = self.connect();
        stream.write_all(bytes).unwrap();
        stream.shutdown(std::net::Shutdown::Write).unwrap();
        let mut line = String::new();
        BufReader::new(stream).read_line(&mut line).unwrap();
        assert!(line.ends_with('\n'));
        serde_json::from_str(&line).unwrap()
    }

    fn request(&self, request: Value) -> Value {
        self.send(format!("{request}\n").as_bytes())
    }

    fn wait_for_exit(&mut self) -> io::Result<ExitStatus> {
        let deadline = Instant::now() + Duration::from_secs(2);
        loop {
            if let Some(status) = self.child.try_wait()? {
                return Ok(status);
            }
            if Instant::now() >= deadline {
                return Err(io::ErrorKind::TimedOut.into());
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    }
}

impl Drop for Simulator {
    fn drop(&mut self) {
        if let Ok(mut stream) = UnixStream::connect(&self.socket) {
            // Give the child a chance to remove its temporary directory.
            let _ = stream.set_write_timeout(Some(Duration::from_secs(1)));
            if stream.write_all(b"{\"command\":\"shutdown\"}\n").is_ok()
                && self.wait_for_exit().is_ok()
            {
                return;
            }
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[test]
fn serves_the_reference_protocol_and_preserves_state_between_connections() {
    let sim = Simulator::start();
    assert_eq!(
        sim.request(json!({"command": "ping"})),
        json!({"ok": true, "pid": sim.child.id()})
    );
    let status: Value =
        serde_json::from_str(include_str!("../../../fixtures/ipc/status.json")).unwrap();
    assert_eq!(
        sim.request(json!({"command": "status", "force": false})),
        status
    );
    assert_eq!(
        sim.request(json!({"command": "refresh", "address": status["address"]})),
        status
    );

    let actions: Vec<Value> =
        serde_json::from_str(include_str!("../../../fixtures/ipc/actions.json")).unwrap();
    for exchange in actions {
        assert_eq!(
            sim.request(exchange["request"].clone()),
            exchange["response"]
        );
    }

    let updated = sim.request(json!({"command": "status", "force": true}));
    assert_eq!(updated["audio"]["volume"], 100);
    assert_eq!(updated["audio"]["muted"], true);
    assert_eq!(updated["powered_on"], true);
    assert_eq!(updated["history"], status["history"]);

    sim.request(json!({"command": "power", "action": "off"}));
    let off = sim.request(json!({"command": "status"}));
    assert_eq!(off["powered_on"], false);
    assert_eq!(
        off["audio"],
        json!({"sink": null, "volume": null, "muted": false})
    );
    assert_eq!(
        sim.request(json!({"command": "volume", "percent": 0}))["ok"],
        false
    );
}

#[test]
fn rejects_invalid_frames_without_blocking_other_clients() {
    let sim = Simulator::start();
    let mut unfinished = sim.connect();
    unfinished.write_all(b"{").unwrap();
    for invalid in [
        b"no es JSON\n".as_slice(),
        b"{\"command\":\"desconocido\"}\n",
        b"{\"command\":\"ping\"}",
        b"{\"command\":\"volume\",\"percent\":\"no\"}\n",
        b"{\"command\":\"status\",\"address\":\"02:00:00:00:00:02\"}\n",
        &[b' '; 16 * 1024],
    ] {
        let response = sim.send(invalid);
        assert_eq!(response["ok"], false);
        assert!(response["error"].is_string());
    }
    assert_eq!(sim.request(json!({"command": "ping"}))["ok"], true);
    unfinished.write_all(b"\"command\":\"ping\"}\n").unwrap();
    let mut line = String::new();
    BufReader::new(unfinished).read_line(&mut line).unwrap();
    assert_eq!(serde_json::from_str::<Value>(&line).unwrap()["ok"], true);
}

#[test]
fn instances_use_separate_private_sockets_and_cleanup_on_shutdown() {
    let mut first = Simulator::start();
    let second = Simulator::start();
    assert_ne!(first.socket, second.socket);
    let directory = first.socket.parent().unwrap();
    let runtime = directory.parent().unwrap().to_owned();
    for (path, expected) in [
        (first.socket.as_path(), 0o600),
        (directory, 0o700),
        (runtime.as_path(), 0o700),
    ] {
        assert_eq!(
            path.metadata().unwrap().permissions().mode() & 0o777,
            expected
        );
    }
    first.request(json!({"command": "ensure_off"}));
    let status = json!({"command": "status"});
    assert_eq!(first.request(status.clone())["powered_on"], false);
    assert_eq!(second.request(status)["powered_on"], true);

    assert_eq!(
        first.request(json!({"command": "shutdown"})),
        json!({"ok": true})
    );
    assert!(first.wait_for_exit().unwrap().success());
    assert!(!runtime.exists());
    assert_eq!(second.request(json!({"command": "ping"}))["ok"], true);
}

#[test]
fn the_shared_cosmic_client_uses_typed_ipc_end_to_end() {
    let simulator = Simulator::start();
    let client = Client::at(simulator.socket.clone()).unwrap();
    let initial = client.status(false).unwrap();
    assert_eq!(initial.percentage, 64);
    let reply = client
        .request(&Request::Volume {
            percent: 48,
            address: Some(initial.address.clone()),
        })
        .unwrap();
    assert_eq!(reply["audio"]["volume"], 48);
    let reply = client
        .request(&Request::Power {
            action: PowerAction::Off,
            address: Some(initial.address),
        })
        .unwrap();
    assert_eq!(reply["action"], "off");
    assert!(!client.status(true).unwrap().powered_on);
}
