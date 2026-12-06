use super::*;

#[tokio::test]
async fn sends_cpc_and_ignores_unrelated_frames_on_an_in_memory_transport() {
    let (client, mut peer) = tokio::io::duplex(128);
    let peer = tokio::spawn(async move {
        let request = Request {
            category: 0,
            operation: 0,
            sequence: 1,
        };
        let expected = request.encode(&cpc::BATTERY_FEATURE.to_be_bytes()).unwrap();
        let mut bytes = vec![0; expected.len()];
        peer.read_exact(&mut bytes).await.unwrap();
        assert_eq!(bytes, expected);
        let unrelated = Request {
            sequence: 9,
            ..request
        }
        .encode(&[2, 0, 0])
        .unwrap();
        let answer = request.encode(&[7, 0, 0]).unwrap();
        peer.write_all(&unrelated).await.unwrap();
        peer.write_all(&answer[..4]).await.unwrap();
        tokio::task::yield_now().await;
        peer.write_all(&answer[4..]).await.unwrap();
    });
    let mut cpc = Cpc::new(client);
    let result = timeout(
        Duration::from_secs(1),
        cpc.feature_index(cpc::BATTERY_FEATURE),
    )
    .await
    .unwrap();
    assert_eq!(result.unwrap(), 7);
    peer.await.unwrap();
}

#[test]
fn legacy_tool_outputs_only_accept_supported_values() {
    assert_eq!(
        parse_rfcomm_channel(
            "Service Name: A2DP\n Channel: 2\nService Name: Serial Port\n Channel: 7\n"
        ),
        Some(7)
    );
    assert_eq!(
        parse_rfcomm_channel("Service Name: SPP\n Channel: 99\n"),
        None
    );
    assert_eq!(
        parse_gatt_battery("handle: 0x0014 \t value: 4f\n"),
        Some(79)
    );
    assert_eq!(
        parse_gatt_battery("Characteristic value/descriptor: 64"),
        Some(100)
    );
    assert_eq!(parse_gatt_battery("value: ff"), None);
    assert_eq!(parse_gatt_battery("value: 10 10"), None);
}

#[test]
fn bluez_selection_prefers_the_connected_adapter_and_keeps_battery_for_that_device() {
    use zbus::{OwnedVariant, Variant};
    let property = |name, value| (name, OwnedVariant::try_from(value).unwrap());
    let address: Address = "02:00:00:00:00:01".parse().unwrap();
    let mut objects = ManagedObjects::new();
    for (index, connected, paired, percentage) in [(0, false, false, 50_u8), (1, true, true, 54_u8)]
    {
        let adapter = format!("/org/bluez/hci{index}");
        let device = format!("{adapter}/dev_02_00_00_00_00_01");
        let host = format!("02:00:00:00:01:0{index}");
        objects.insert(
            adapter.try_into().unwrap(),
            HashMap::from([(
                "org.bluez.Adapter1".try_into().unwrap(),
                HashMap::from([
                    property("Powered".into(), Variant::from(true)),
                    property("Address".into(), Variant::from(host)),
                ]),
            )]),
        );
        objects.insert(
            device.try_into().unwrap(),
            HashMap::from([
                (
                    "org.bluez.Device1".try_into().unwrap(),
                    HashMap::from([
                        property("Address".into(), Variant::from(address.to_string())),
                        property("Connected".into(), Variant::from(connected)),
                        property("Bonded".into(), Variant::from(paired)),
                    ]),
                ),
                (
                    "org.bluez.Battery1".try_into().unwrap(),
                    HashMap::from([property("Percentage".into(), Variant::from(percentage))]),
                ),
            ]),
        );
    }
    assert_eq!(devices(&objects, address)[0].battery, Some(54));
    assert_eq!(adapters(&objects, address, false)[0].0, "hci1");
    let path: OwnedObjectPath = "/org/bluez/hci1/dev_02_00_00_00_00_01".try_into().unwrap();
    let (name, disconnected) = property("Connected".into(), Variant::from(false));
    objects
        .get_mut(&path)
        .unwrap()
        .get_mut("org.bluez.Device1")
        .unwrap()
        .insert(name, disconnected);
    let waking = adapters(&objects, address, true);
    assert_eq!(waking.len(), 1);
    assert_eq!(waking[0].0, "hci1");
}
