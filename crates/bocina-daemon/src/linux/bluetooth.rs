use std::collections::HashMap;
use std::time::Duration;

use anyhow::{Context, Result, anyhow, bail};
use bluer::Address;
use bluer::rfcomm::{SocketAddr, Stream};
use bocina_core::ChargingState;
use bocina_core::battery::{decode_battery_percentage, decode_charging_info};
use bocina_core::cpc::{self, Reply, Request, Sequence};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::time::timeout;
use zbus::fdo::{ManagedObjects, ObjectManagerProxy};
use zbus::{Connection, OwnedObjectPath, Proxy};

use super::command_output;

const BLUEZ: &str = "org.bluez";
const BATTERY_UUID: &str = "00002a19-0000-1000-8000-00805f9b34fb";

pub struct Bluetooth {
    bus: Connection,
    address: Address,
}

pub struct Device {
    path: OwnedObjectPath,
    pub connected: bool,
    paired: bool,
    pub name: String,
    battery: Option<u8>,
}

pub struct BatteryReading {
    pub percentage: u8,
    pub source: &'static str,
    pub charging: Option<ChargingState>,
}

impl Bluetooth {
    pub fn new(bus: Connection, address: Address) -> Self {
        Self { bus, address }
    }

    async fn objects(&self) -> Result<ManagedObjects> {
        let proxy = ObjectManagerProxy::builder(&self.bus)
            .destination(BLUEZ)
            .path("/")
            .build()
            .await?;
        Ok(proxy.get_managed_objects().await?)
    }

    pub async fn device(&self) -> Result<Option<Device>> {
        Ok(devices(&self.objects().await?, self.address)
            .into_iter()
            .next())
    }

    pub async fn battery(&self, device: &Device) -> Result<BatteryReading> {
        let cpc = timeout(Duration::from_secs(4), async {
            let mut cpc = self.cpc().await?;
            let feature = cpc.feature_index(cpc::BATTERY_FEATURE).await?;
            let payload = cpc.request(feature, 0, &[]).await?;
            Ok::<_, anyhow::Error>(decode_charging_info(&payload)?)
        });
        if let Ok(Ok(charging)) = cpc.await {
            return Ok(BatteryReading {
                percentage: charging.battery_level,
                source: "CPC battery feature",
                charging: Some(charging),
            });
        }
        if let Some(percentage) = device.battery {
            return Ok(BatteryReading {
                percentage,
                source: "BlueZ Battery1",
                charging: None,
            });
        }
        let percentage = self.read_gatt_battery(device).await?;
        Ok(BatteryReading {
            percentage,
            source: "GATT 0x2A19",
            charging: None,
        })
    }

    async fn read_gatt_battery(&self, device: &Device) -> Result<u8> {
        let objects = self.objects().await?;
        if let Some(path) = battery_characteristic(&objects, &device.path) {
            let read = async {
                let proxy = Proxy::new(
                    &self.bus,
                    BLUEZ,
                    path.as_str(),
                    "org.bluez.GattCharacteristic1",
                )
                .await?;
                let options = HashMap::<&str, zbus::Variant<'_>>::new();
                let payload: Vec<u8> = proxy.call("ReadValue", &(options,)).await?;
                decode_battery_percentage(&payload).context("Respuesta GATT de batería inválida.")
            };
            if let Ok(Ok(percentage)) = timeout(Duration::from_secs(2), read).await {
                return Ok(percentage);
            }
        }

        let adapter = device
            .path
            .as_str()
            .split('/')
            .nth(3)
            .context("Ruta BlueZ inválida.")?;
        let address = self.address.to_string();
        let output = command_output(
            "gatttool",
            &[
                "-i",
                adapter,
                "-b",
                &address,
                "--char-read",
                "-u",
                BATTERY_UUID,
            ],
            Duration::from_secs(4),
        )
        .await?;
        parse_gatt_battery(&output).context("La bocina no publicó un porcentaje de batería válido.")
    }

    async fn cpc(&self) -> Result<Cpc<Stream>> {
        let address = self.address.to_string();
        // Preserve the conventional channel when SDP is unavailable.
        let channel = command_output("sdptool", &["browse", &address], Duration::from_millis(600))
            .await
            .ok()
            .and_then(|output| parse_rfcomm_channel(&output))
            .unwrap_or(1);
        let stream = Stream::connect(SocketAddr::new(self.address, channel)).await?;
        Ok(Cpc::new(stream))
    }

    pub async fn power_on(&self) -> Result<String> {
        self.legacy_power("01").await
    }

    pub async fn power_off(&self, remaining: Duration) -> Result<()> {
        let attempt_cpc = async {
            let mut cpc = self.cpc().await?;
            let feature = cpc.feature_index(cpc::REMOTE_POWER_FEATURE).await?;
            cpc.request(feature, 1, &[1]).await?;
            cpc.request(feature, 2, &[0]).await?;
            Ok::<_, anyhow::Error>(())
        };
        // Leave room for BLE fallback inside the caller's shared deadline.
        match timeout(remaining.mul_f32(0.75), attempt_cpc).await {
            Ok(Ok(())) => Ok(()),
            result => self.legacy_power("02").await.map(|_| ()).with_context(|| {
                let reason = match result {
                    Ok(Err(error)) => error.to_string(),
                    Err(_) => "se agotó el tiempo de CPC".into(),
                    Ok(Ok(())) => unreachable!("successful CPC request already handled"),
                };
                format!("Fallaron CPC ({reason}) y el respaldo BLE.")
            }),
        }
    }

    async fn legacy_power(&self, value: &str) -> Result<String> {
        let objects = self.objects().await?;
        let waking = value == "01";
        let adapters = adapters(&objects, self.address, waking);
        if adapters.is_empty() {
            bail!("No se encontró un adaptador Bluetooth habilitado.");
        }
        let address = self.address.to_string();
        let mut errors = Vec::new();
        let attempt = if waking {
            Duration::from_secs(8)
        } else {
            Duration::from_secs(4)
        };
        for (adapter, host) in adapters {
            let payload = format!("{}{value}", host.to_string().replace(':', ""));
            let result = command_output(
                "gatttool",
                &[
                    "-i",
                    &adapter,
                    "-b",
                    &address,
                    "--char-write-req",
                    "-a",
                    "0x0003",
                    "-n",
                    &payload,
                ],
                attempt,
            )
            .await;
            match result {
                Ok(output) if output.to_ascii_lowercase().contains("successfully") => {
                    return Ok(adapter);
                }
                Ok(_) => errors.push(format!("{adapter}: no confirmó la escritura BLE")),
                Err(error) => errors.push(format!("{adapter}: {error:#}")),
            }
        }
        Err(anyhow!(
            "No se pudo enviar la orden BLE: {}",
            errors.join("; ")
        ))
    }
}

fn devices(objects: &ManagedObjects, address: Address) -> Vec<Device> {
    let mut devices: Vec<_> = objects
        .iter()
        .filter_map(|(path, interfaces)| {
            let device = interfaces.get("org.bluez.Device1")?;
            let found = <&str>::try_from(device.get("Address")?)
                .ok()?
                .parse()
                .ok()?;
            if address != found {
                return None;
            }
            let name = device
                .get("Alias")
                .and_then(|value| <&str>::try_from(value).ok())
                .unwrap_or("Bocina Bluetooth")
                .to_owned();
            let connected = device
                .get("Connected")
                .and_then(|value| bool::try_from(value).ok())
                .unwrap_or(false);
            let paired = ["Bonded", "Paired"].into_iter().any(|property| {
                device
                    .get(property)
                    .and_then(|value| bool::try_from(value).ok())
                    == Some(true)
            });
            let battery = interfaces.get("org.bluez.Battery1").and_then(|info| {
                decode_battery_percentage(&[u8::try_from(info.get("Percentage")?).ok()?])
            });
            Some(Device {
                path: path.clone(),
                connected,
                paired,
                name,
                battery,
            })
        })
        .collect();
    devices.sort_by(|a, b| {
        b.connected
            .cmp(&a.connected)
            .then_with(|| b.paired.cmp(&a.paired))
            .then_with(|| a.path.cmp(&b.path))
    });
    devices
}

fn adapters(objects: &ManagedObjects, address: Address, waking: bool) -> Vec<(String, Address)> {
    let known_devices = devices(objects, address);
    let has_pairing = known_devices.iter().any(|device| device.paired);
    let mut adapters: Vec<_> = objects
        .iter()
        .filter_map(|(path, interfaces)| {
            let adapter = interfaces.get("org.bluez.Adapter1")?;
            if !bool::try_from(adapter.get("Powered")?).ok()? {
                return None;
            }
            let host = <&str>::try_from(adapter.get("Address")?)
                .ok()?
                .parse()
                .ok()?;
            let name = path.as_str().rsplit('/').next()?.to_owned();
            let priority = known_devices.iter().position(|device| {
                device
                    .path
                    .as_str()
                    .rsplit_once('/')
                    .is_some_and(|(parent, _)| parent == path.as_str())
            });
            if waking && has_pairing && !priority.is_some_and(|index| known_devices[index].paired) {
                return None;
            }
            Some((priority.unwrap_or(usize::MAX), name, host))
        })
        .collect();
    adapters.sort();
    adapters
        .into_iter()
        .map(|(_, name, host)| (name, host))
        .collect()
}

fn battery_characteristic<'a>(
    objects: &'a ManagedObjects,
    device: &OwnedObjectPath,
) -> Option<&'a OwnedObjectPath> {
    objects.iter().find_map(|(path, interfaces)| {
        let suffix = path.as_str().strip_prefix(device.as_str())?;
        if !suffix.starts_with('/') {
            return None;
        }
        let properties = interfaces.get("org.bluez.GattCharacteristic1")?;
        let uuid = <&str>::try_from(properties.get("UUID")?).ok()?;
        uuid.eq_ignore_ascii_case(BATTERY_UUID).then_some(path)
    })
}

fn parse_gatt_battery(output: &str) -> Option<u8> {
    let (_, value) = output
        .rsplit_once("value:")
        .or_else(|| output.rsplit_once("Characteristic value/descriptor:"))?;
    let first_line = value.lines().next()?.trim();
    if first_line.len() != 2 {
        return None;
    }
    decode_battery_percentage(&[u8::from_str_radix(first_line, 16).ok()?])
}

fn parse_rfcomm_channel(output: &str) -> Option<u8> {
    output.split("Service Name:").find_map(|block| {
        let block = block.to_ascii_lowercase();
        if !(block.contains("serial port") || block.contains("everboom") || block.contains("spp")) {
            return None;
        }
        let (_, channel) = block.split_once("channel:")?;
        channel
            .split_whitespace()
            .next()?
            .parse()
            .ok()
            .filter(|channel| (1..=30).contains(channel))
    })
}

struct Cpc<S> {
    stream: S,
    sequence: Sequence,
    buffer: Vec<u8>,
}

impl<S: AsyncRead + AsyncWrite + Unpin> Cpc<S> {
    fn new(stream: S) -> Self {
        Self {
            stream,
            sequence: Sequence::default(),
            buffer: Vec::new(),
        }
    }

    async fn request(&mut self, category: u8, operation: u8, payload: &[u8]) -> Result<Vec<u8>> {
        let request = Request {
            category,
            operation,
            sequence: self.sequence.advance(),
        };
        self.stream.write_all(&request.encode(payload)?).await?;
        let mut bytes = [0; 4096];
        loop {
            let read = self.stream.read(&mut bytes).await?;
            if read == 0 {
                bail!("La bocina cerró la conexión CPC.");
            }
            self.buffer.extend_from_slice(&bytes[..read]);
            for frame in cpc::extract_frames(&mut self.buffer) {
                match request.reply(&frame) {
                    Some(Reply::Payload(data)) => return Ok(data.to_vec()),
                    Some(Reply::Rejected(code)) => {
                        bail!("La bocina rechazó la orden CPC ({code}).")
                    }
                    None => {}
                }
            }
        }
    }

    async fn feature_index(&mut self, feature: u16) -> Result<u8> {
        let reply = self.request(0, 0, &feature.to_be_bytes()).await?;
        cpc::feature_index(&reply).context("La bocina no ofrece la función CPC pedida.")
    }
}

#[cfg(test)]
mod tests;
