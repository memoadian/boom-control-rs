use bocina_core::{Command, Status};
use serde_json::{Value, json};

#[test]
fn accepts_both_clients_volume_encodings() {
    for encoded in [json!(32), json!("32")] {
        let request = json!({"command": "volume", "percent": encoded, "address": null});
        assert!(matches!(
            serde_json::from_value(request).unwrap(),
            Command::Volume {
                percent: 32,
                address: None
            }
        ));
    }
}

#[test]
fn status_request_defaults_to_non_forced_read() {
    let request = serde_json::from_str(r#"{"command":"status"}"#).unwrap();
    assert!(matches!(
        request,
        Command::Status {
            force: false,
            address: None
        }
    ));
}

#[test]
fn round_trips_status_with_and_without_charging_data() {
    let mut fixture: Value =
        serde_json::from_str(include_str!("../../../fixtures/ipc/status.json")).unwrap();
    let status: Status = serde_json::from_value(fixture.clone()).unwrap();
    assert_eq!(serde_json::to_value(status).unwrap(), fixture);
    fixture["charging"] = Value::Null;
    fixture["history"][0]["charging_code"] = Value::Null;
    let status: Status = serde_json::from_value(fixture.clone()).unwrap();
    assert_eq!(serde_json::to_value(status).unwrap(), fixture);
}
