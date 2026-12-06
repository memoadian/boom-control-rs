//! Framing for the BOOM 4 control channel, independent of RFCOMM transport.

use std::fmt;

pub const BATTERY_FEATURE: u16 = 0x0104;
pub const REMOTE_POWER_FEATURE: u16 = 0x0106;

const MARKER: u8 = 0x13;
const LENGTH_TAG: u8 = 0xA0;
const MAX_PAYLOAD: usize = 0x0FFF - 3;

pub fn crc16(data: &[u8]) -> u16 {
    let mut crc = 0xFFFF;
    for &byte in data {
        crc ^= u16::from(byte);
        for _ in 0..8 {
            crc = if crc & 1 == 0 {
                crc >> 1
            } else {
                (crc >> 1) ^ 0x8408
            };
        }
    }
    crc
}

#[derive(Debug, Eq, PartialEq)]
pub enum EncodeError {
    OperationOrSequenceOutOfRange,
    PayloadTooLarge,
}

impl fmt::Display for EncodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::OperationOrSequenceOutOfRange => {
                "CPC operation and sequence must fit in four bits"
            }
            Self::PayloadTooLarge => "CPC payload exceeds the frame length limit",
        })
    }
}

impl std::error::Error for EncodeError {}

pub struct Request {
    pub category: u8,
    pub operation: u8,
    pub sequence: u8,
}

impl Request {
    pub fn encode(&self, payload: &[u8]) -> Result<Vec<u8>, EncodeError> {
        if self.operation > 0xF || self.sequence > 0xF {
            return Err(EncodeError::OperationOrSequenceOutOfRange);
        }
        if payload.len() > MAX_PAYLOAD {
            return Err(EncodeError::PayloadTooLarge);
        }
        let body_len = (payload.len() + 3) as u16;
        let [high, low] = body_len.to_be_bytes();
        let mut frame = Vec::with_capacity(usize::from(body_len) + 5);
        frame.extend([
            MARKER,
            LENGTH_TAG | high,
            low,
            0,
            self.category,
            self.operation_sequence(),
        ]);
        frame.extend(payload);
        frame.extend(crc16(&frame).to_le_bytes());
        Ok(frame)
    }

    pub fn reply<'a>(&self, frame: &'a Frame) -> Option<Reply<'a>> {
        let bytes = frame.as_bytes();
        if bytes[4] != self.category || bytes[5] != self.operation_sequence() {
            return None;
        }
        let payload = &bytes[6..bytes.len() - 2];
        if bytes[3] == 0xFF && !payload.is_empty() {
            return Some(Reply::Rejected(payload[0]));
        }
        Some(Reply::Payload(payload))
    }

    fn operation_sequence(&self) -> u8 {
        (self.operation << 4) | self.sequence
    }
}

#[derive(Debug, Eq, PartialEq)]
pub enum Reply<'a> {
    Payload(&'a [u8]),
    Rejected(u8),
}

#[derive(Debug)]
pub struct Frame(Vec<u8>);

impl Frame {
    pub fn as_bytes(&self) -> &[u8] {
        &self.0
    }
}

/// Extract complete frames, leaving a partial frame for the next read.
pub fn extract_frames(buffer: &mut Vec<u8>) -> Vec<Frame> {
    let mut frames = Vec::new();
    let mut consumed = 0;
    while let [marker, high, low, ..] = buffer[consumed..] {
        let body_len = (usize::from(high & 0x0F) << 8) | usize::from(low);
        if marker != MARKER || high & 0xF0 != LENGTH_TAG || body_len < 3 {
            consumed += 1;
            continue;
        }
        let end = consumed + body_len + 5;
        if end > buffer.len() {
            break;
        }
        let trailer = u16::from_le_bytes([buffer[end - 2], buffer[end - 1]]);
        // Some replies use zero in place of a checksum, as accepted by Python.
        if trailer != 0 && trailer != crc16(&buffer[consumed..end - 2]) {
            consumed += 1;
            continue;
        }
        frames.push(Frame(buffer[consumed..end].to_vec()));
        consumed = end;
    }
    buffer.drain(..consumed);
    frames
}

#[derive(Default)]
pub struct Sequence(u8);

impl Sequence {
    pub fn advance(&mut self) -> u8 {
        self.0 = self.0 % 15 + 1;
        self.0
    }
}

pub fn feature_index(payload: &[u8]) -> Option<u8> {
    match payload {
        [index, _, _] if *index != 0 => Some(*index),
        _ => None,
    }
}
