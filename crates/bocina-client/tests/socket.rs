use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixListener;

use bocina_client::Client;
use bocina_core::Command;

#[test]
fn unavailable_daemon_is_an_error_on_the_selected_socket() {
    let temp = tempfile::tempdir().unwrap();
    let client = Client::at(temp.path().join("missing.sock")).unwrap();
    let error = client.request(&Command::Ping).unwrap_err();
    assert!(error.to_string().contains("missing.sock"));
}

#[test]
fn rejects_truncated_responses_and_preserves_daemon_errors() {
    for (response, expected) in [
        (b"{\"ok\":true}".as_slice(), "Respuesta incompleta"),
        (b"{}\n".as_slice(), "no indica"),
        (
            b"{\"ok\":false,\"error\":\"Sin salida Bluetooth\"}\n".as_slice(),
            "Sin salida Bluetooth",
        ),
    ] {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("control.sock");
        let server = UnixListener::bind(&path).unwrap();
        let peer = std::thread::spawn(move || {
            let (mut stream, _) = server.accept().unwrap();
            let mut request = String::new();
            BufReader::new(&stream).read_line(&mut request).unwrap();
            assert_eq!(request, "{\"command\":\"ping\"}\n");
            stream.write_all(response).unwrap();
        });
        let error = Client::at(path)
            .unwrap()
            .request(&Command::Ping)
            .unwrap_err();
        peer.join().unwrap();
        assert!(error.to_string().contains(expected));
    }
}
